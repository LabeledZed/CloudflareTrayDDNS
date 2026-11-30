import copy
import ipaddress
import json
import os
import sys
import threading
import time
from datetime import datetime
import tkinter as tk
from tkinter import messagebox, ttk

import pystray
from pystray import MenuItem as item
from PIL import Image
import requests


UPDATE_INTERVAL_SECONDS = 600  # 10 minutes
REQUEST_TIMEOUT = 15  # seconds
MAX_LOG_BYTES = 256 * 1024  # 256 KB

EXAMPLE_CONFIG = {
    "records": [
        {
            "api_token": "your_api_token",
            "zone_id": "your_zone_id",
            "record_name": "example.com",
            "proxied": True,
        },
        {
            "api_token": "another_api_token",
            "zone_id": "another_zone_id",
            "record_name": "sub.example.com",
            "proxied": False,
        },
    ]
}

PLACEHOLDER_TOKENS = {"", "your_api_token", "another_api_token"}
PLACEHOLDER_ZONES = {"", "your_zone_id", "another_zone_id"}
PLACEHOLDER_NAMES = {"", "example.com", "sub.example.com"}

if getattr(sys, "frozen", False):
    RESOURCE_DIR = sys._MEIPASS
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    RESOURCE_DIR = os.path.dirname(os.path.abspath(__file__))
    APP_DIR = RESOURCE_DIR

CONFIG_PATH = os.path.join(APP_DIR, "config.json")
LOG_PATH = os.path.join(APP_DIR, "debug.log")
ICON_PATH = os.path.join(RESOURCE_DIR, "icon.ico")
if not os.path.isfile(ICON_PATH):
    ICON_PATH = os.path.join(APP_DIR, "icon.ico")

log_lock = threading.Lock()
config_lock = threading.Lock()
stop_event = threading.Event()
wake_event = threading.Event()


def log(message):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {message}"
    with log_lock:
        try:
            if os.path.isfile(LOG_PATH) and os.path.getsize(LOG_PATH) > MAX_LOG_BYTES:
                with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()[-500:]
                with open(LOG_PATH, "w", encoding="utf-8") as f:
                    f.writelines(lines)
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
    if sys.stdout is not None:
        try:
            print(line, flush=True)
        except OSError:
            pass


def save_config(config):
    with config_lock:
        with open(CONFIG_PATH, "w", encoding="utf-8") as file:
            json.dump(config, file, indent=4)


def ensure_config():
    """Load config.json, creating it from EXAMPLE_CONFIG if it does not exist."""
    with config_lock:
        if not os.path.isfile(CONFIG_PATH):
            with open(CONFIG_PATH, "w", encoding="utf-8") as file:
                json.dump(EXAMPLE_CONFIG, file, indent=4)
            log("config.json not found. Created example configuration.")
            return copy.deepcopy(EXAMPLE_CONFIG)
        with open(CONFIG_PATH, "r", encoding="utf-8") as file:
            return json.load(file)


def load_config_safe():
    try:
        return ensure_config()
    except json.JSONDecodeError as e:
        log(f"Error: Invalid JSON format in config.json: {e}")
        return None
    except OSError as e:
        log(f"Error reading config.json: {e}")
        return None


def is_example_config(config):
    if not isinstance(config, dict):
        return True
    records = config.get("records")
    if not isinstance(records, list) or len(records) == 0:
        return True
    for record in records:
        if not isinstance(record, dict):
            return True
        token = str(record.get("api_token", "")).strip()
        zone = str(record.get("zone_id", "")).strip()
        name = str(record.get("record_name", "")).strip().lower()
        if (
            token in PLACEHOLDER_TOKENS
            or zone in PLACEHOLDER_ZONES
            or name in PLACEHOLDER_NAMES
        ):
            return True
    return False


def get_current_ipv4():
    try:
        response = requests.get("https://api.ipify.org", timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        ipv4 = response.text.strip()
        ipaddress.IPv4Address(ipv4)
        log(f"Current IPv4: {ipv4}")
        return ipv4
    except (requests.RequestException, ValueError) as e:
        log(f"Error getting IPv4 address: {e}")
        return None


def get_current_ipv6():
    try:
        response = requests.get("https://api6.ipify.org", timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        ipv6 = response.text.strip()
        ipaddress.IPv6Address(ipv6)
        log(f"Current IPv6: {ipv6}")
        return ipv6
    except (requests.RequestException, ValueError):
        log("IPv6 address unavailable (skipping AAAA updates).")
        return None


def get_dns_records(api_token, zone_id, record_name):
    """Fetch existing A and AAAA DNS records for record_name from Cloudflare."""
    url = f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records"
    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }
    params = {"name": record_name}

    try:
        response = requests.get(
            url, headers=headers, params=params, timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
        payload = response.json()
        if not payload.get("success", True):
            log(f"Cloudflare API error for {record_name}: {payload.get('errors')}")
            return None, None
        records = payload.get("result", [])

        record_a = None
        record_aaaa = None
        for rec in records:
            rec_type = rec.get("type")
            if rec_type == "A" and record_a is None:
                record_a = rec
            elif rec_type == "AAAA" and record_aaaa is None:
                record_aaaa = rec

        if record_a:
            log(f"Found A record ID for {record_name}: {record_a['id']}")
        if record_aaaa:
            log(f"Found AAAA record ID for {record_name}: {record_aaaa['id']}")
        if not record_a and not record_aaaa:
            log(f"No A or AAAA record found for: {record_name}")

        return record_a, record_aaaa
    except requests.RequestException as e:
        log(f"Error getting record ID for {record_name}: {e}")
        if e.response is not None:
            log(f"Response details: {e.response.text}")
        return None, None


def update_record(api_token, zone_id, record, record_name, ip_address, proxied, record_type):
    if record.get("content") == ip_address and bool(record.get("proxied", False)) == bool(proxied):
        log(
            f"No change needed for {record_name} ({record_type}): "
            f"already {ip_address} with proxied={proxied}."
        )
        return

    url = f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records/{record['id']}"
    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }
    data = {
        "type": record_type,
        "name": record_name,
        "content": ip_address,
        "ttl": 1,  # Auto TTL
        "proxied": bool(proxied),
    }

    try:
        response = requests.put(url, headers=headers, json=data, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        log(
            f"Successfully updated {record_name} ({record_type}) "
            f"to IP {ip_address} with proxied={proxied}."
        )
    except requests.RequestException as e:
        log(f"Error updating record {record_name} ({record_type}): {e}")
        if e.response is not None:
            log(f"Response details: {e.response.text}")


def run_update_cycle():
    config = load_config_safe()
    if config is None:
        log("Skipping update cycle due to configuration error.")
        return

    if is_example_config(config):
        log("Example configuration detected. Waiting for user to update configuration.")
        return

    current_ipv4 = get_current_ipv4()
    current_ipv6 = get_current_ipv6()

    if current_ipv4 is None and current_ipv6 is None:
        log("Failed to retrieve current IP addresses. Skipping update.")
        return

    for record in config.get("records", []):
        if stop_event.is_set():
            return

        api_token = str(record.get("api_token", "")).strip()
        zone_id = str(record.get("zone_id", "")).strip()
        record_name = str(record.get("record_name", "")).strip()
        proxied = bool(record.get("proxied", False))

        if not api_token or not zone_id or not record_name:
            log(f"Skipping incomplete record entry: {record_name or '(unnamed)'}")
            continue

        log(f"Processing record: {record_name}")
        record_a, record_aaaa = get_dns_records(api_token, zone_id, record_name)

        if record_a and current_ipv4:
            update_record(api_token, zone_id, record_a, record_name, current_ipv4, proxied, "A")

        if record_aaaa and current_ipv6:
            update_record(api_token, zone_id, record_aaaa, record_name, current_ipv6, proxied, "AAAA")


def updater_loop():
    log("--- Starting Cloudflare Dynamic IP Updater ---")
    while not stop_event.is_set():
        wake_event.clear()
        try:
            run_update_cycle()
        except Exception as e:
            log(f"Unexpected error during update cycle: {e}")

        deadline = time.monotonic() + UPDATE_INTERVAL_SECONDS
        while not stop_event.is_set() and not wake_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            wake_event.wait(timeout=min(1.0, remaining))


class ConfigWindow:
    def __init__(self, root):
        self.root = root
        self.window = None
        self.records = []
        self.selected_index = None
        self._syncing = False

    def open(self):
        if self.window is not None and self.window.winfo_exists():
            self.window.deiconify()
            self.window.lift()
            self.window.focus_force()
            return

        config = load_config_safe()
        if config is None:
            messagebox.showerror(
                "Error",
                "Invalid JSON format in config.json.\n"
                "Please fix or delete config.json and try again.",
                parent=self.root,
            )
            return

        self.records = copy.deepcopy(config.get("records", []))
        self.selected_index = None

        win = tk.Toplevel(self.root)
        self.window = win
        win.title("Cloudflare DDNS - Configuration")
        win.geometry("560x320")
        win.minsize(480, 280)
        try:
            if os.path.isfile(ICON_PATH):
                win.iconbitmap(ICON_PATH)
        except tk.TclError:
            pass

        main_frame = ttk.Frame(win, padding=10)
        main_frame.pack(fill=tk.BOTH, expand=True)
        main_frame.columnconfigure(1, weight=1)
        main_frame.rowconfigure(0, weight=1)

        # Left side: records list
        left_frame = ttk.Frame(main_frame)
        left_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        left_frame.rowconfigure(1, weight=1)
        left_frame.columnconfigure(0, weight=1)

        ttk.Label(left_frame, text="Records").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))

        self.listbox = tk.Listbox(left_frame, width=24, exportselection=False)
        self.listbox.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(left_frame, orient=tk.VERTICAL, command=self.listbox.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.listbox.config(yscrollcommand=scrollbar.set)
        self.listbox.bind("<<ListboxSelect>>", self._on_select)

        list_btn_frame = ttk.Frame(left_frame)
        list_btn_frame.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Button(list_btn_frame, text="Add", command=self._add_record).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 3))
        ttk.Button(list_btn_frame, text="Remove", command=self._remove_record).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(3, 0))

        # Right side: record editor
        right_frame = ttk.LabelFrame(main_frame, text="Record Details", padding=10)
        right_frame.grid(row=0, column=1, sticky="nsew")
        right_frame.columnconfigure(1, weight=1)

        self.name_var = tk.StringVar()
        self.zone_var = tk.StringVar()
        self.token_var = tk.StringVar()
        self.proxied_var = tk.BooleanVar(value=False)

        self.name_var.trace_add("write", self._on_field_change)
        self.zone_var.trace_add("write", self._on_field_change)
        self.token_var.trace_add("write", self._on_field_change)
        self.proxied_var.trace_add("write", self._on_field_change)

        ttk.Label(right_frame, text="Record Name:").grid(row=0, column=0, sticky="w", pady=4, padx=(0, 8))
        self.name_entry = ttk.Entry(right_frame, textvariable=self.name_var)
        self.name_entry.grid(row=0, column=1, sticky="ew", pady=4)

        ttk.Label(right_frame, text="Zone ID:").grid(row=1, column=0, sticky="w", pady=4, padx=(0, 8))
        self.zone_entry = ttk.Entry(right_frame, textvariable=self.zone_var)
        self.zone_entry.grid(row=1, column=1, sticky="ew", pady=4)

        ttk.Label(right_frame, text="API Token:").grid(row=2, column=0, sticky="w", pady=4, padx=(0, 8))
        self.token_entry = ttk.Entry(right_frame, textvariable=self.token_var)
        self.token_entry.grid(row=2, column=1, sticky="ew", pady=4)

        self.proxied_check = ttk.Checkbutton(
            right_frame, text="Proxied (Cloudflare Proxy)", variable=self.proxied_var
        )
        self.proxied_check.grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 4))

        # Bottom buttons
        bottom_frame = ttk.Frame(main_frame)
        bottom_frame.grid(row=1, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(bottom_frame, text="Cancel", command=self._close).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(bottom_frame, text="Save", command=self._save).pack(side=tk.RIGHT)

        self._refresh_listbox()
        if self.records:
            self._select_index(0)
        else:
            self._set_fields_state(False)

        win.protocol("WM_DELETE_WINDOW", self._close)
        win.lift()
        win.focus_force()

    def _format_label(self, record):
        name = str(record.get("record_name", "")).strip() or "(New Record)"
        return f"{name} (Proxied)" if record.get("proxied") else name

    def _refresh_listbox(self):
        self.listbox.delete(0, tk.END)
        for rec in self.records:
            self.listbox.insert(tk.END, self._format_label(rec))

    def _set_fields_state(self, enabled):
        state = tk.NORMAL if enabled else tk.DISABLED
        self.name_entry.config(state=state)
        self.zone_entry.config(state=state)
        self.token_entry.config(state=state)
        self.proxied_check.config(state=state)

    def _select_index(self, idx):
        self.listbox.selection_clear(0, tk.END)
        self.listbox.selection_set(idx)
        self.listbox.activate(idx)
        self.listbox.see(idx)
        self._load_record_into_fields(idx)

    def _load_record_into_fields(self, idx):
        self._syncing = True
        try:
            self.selected_index = idx
            rec = self.records[idx]
            self._set_fields_state(True)
            self.name_var.set(rec.get("record_name", ""))
            self.zone_var.set(rec.get("zone_id", ""))
            self.token_var.set(rec.get("api_token", ""))
            self.proxied_var.set(bool(rec.get("proxied", False)))
        finally:
            self._syncing = False

    def _on_select(self, _event=None):
        selection = self.listbox.curselection()
        if not selection:
            return
        idx = selection[0]
        if idx == self.selected_index:
            return
        self._load_record_into_fields(idx)

    def _on_field_change(self, *_args):
        if self._syncing or self.selected_index is None:
            return
        rec = self.records[self.selected_index]
        rec["record_name"] = self.name_var.get()
        rec["zone_id"] = self.zone_var.get()
        rec["api_token"] = self.token_var.get()
        rec["proxied"] = bool(self.proxied_var.get())

        idx = self.selected_index
        new_label = self._format_label(rec)
        if self.listbox.get(idx) != new_label:
            self.listbox.delete(idx)
            self.listbox.insert(idx, new_label)
            self.listbox.selection_set(idx)

    def _add_record(self):
        self.records.append(
            {
                "api_token": "",
                "zone_id": "",
                "record_name": "",
                "proxied": False,
            }
        )
        self._refresh_listbox()
        self._select_index(len(self.records) - 1)
        self.name_entry.focus_set()

    def _remove_record(self):
        if self.selected_index is None or not self.records:
            return
        idx = self.selected_index
        self.records.pop(idx)
        self._refresh_listbox()
        if self.records:
            self._select_index(min(idx, len(self.records) - 1))
        else:
            self._syncing = True
            self.selected_index = None
            self.name_var.set("")
            self.zone_var.set("")
            self.token_var.set("")
            self.proxied_var.set(False)
            self._set_fields_state(False)
            self._syncing = False

    def _save(self):
        if not self.records:
            messagebox.showwarning(
                "Invalid Configuration",
                "Please add at least one DNS record before saving.",
                parent=self.window,
            )
            return

        cleaned = []
        for i, rec in enumerate(self.records, start=1):
            name = str(rec.get("record_name", "")).strip()
            zone = str(rec.get("zone_id", "")).strip()
            token = str(rec.get("api_token", "")).strip()
            proxied = bool(rec.get("proxied", False))
            if not name or not zone or not token:
                messagebox.showwarning(
                    "Invalid Configuration",
                    f"Record #{i} is missing Record Name, Zone ID, or API Token.",
                    parent=self.window,
                )
                self._select_index(i - 1)
                return
            cleaned.append(
                {
                    "api_token": token,
                    "zone_id": zone,
                    "record_name": name,
                    "proxied": proxied,
                }
            )

        new_config = {"records": cleaned}
        if is_example_config(new_config):
            messagebox.showwarning(
                "Example Configuration",
                "Please replace the example placeholder values with your actual Cloudflare details.",
                parent=self.window,
            )
            return

        try:
            save_config(new_config)
        except OSError as e:
            messagebox.showerror("Error", f"Failed to save config.json:\n{e}", parent=self.window)
            return

        log("Configuration saved. Triggering DNS update check.")
        wake_event.set()
        self._close()

    def _close(self):
        if self.window is not None and self.window.winfo_exists():
            self.window.destroy()
        self.window = None


def create_fallback_icon():
    return Image.new("RGB", (64, 64), color=(243, 128, 32))


def main():
    root = tk.Tk()
    root.withdraw()
    try:
        if os.path.isfile(ICON_PATH):
            root.iconbitmap(ICON_PATH)
    except tk.TclError:
        pass

    config_window = ConfigWindow(root)

    try:
        initial_config = ensure_config()
    except json.JSONDecodeError:
        messagebox.showerror(
            "Error",
            "Invalid JSON format in config.json.\nPlease fix or delete config.json and restart.",
            parent=root,
        )
        root.destroy()
        sys.exit(1)
    except OSError as e:
        messagebox.showerror("Error", f"Could not read or create config.json:\n{e}", parent=root)
        root.destroy()
        sys.exit(1)

    if os.path.isfile(ICON_PATH):
        with Image.open(ICON_PATH) as img:
            tray_image = img.copy()
    else:
        tray_image = create_fallback_icon()

    tray_icon_holder = {"icon": None}

    def on_configure(_icon=None, _item=None):
        root.after(0, config_window.open)

    def on_update_now(_icon=None, _item=None):
        log("Manual DNS update requested from tray.")
        wake_event.set()

    def on_quit(_icon=None, _item=None):
        stop_event.set()
        wake_event.set()
        if tray_icon_holder["icon"] is not None:
            tray_icon_holder["icon"].stop()
        root.after(0, root.quit)

    menu = pystray.Menu(
        item("Configure", on_configure, default=True),
        item("Update Now", on_update_now),
        pystray.Menu.SEPARATOR,
        item("Quit", on_quit),
    )
    tray_icon = pystray.Icon("CloudflareTrayDDNS", tray_image, "Cloudflare DDNS", menu)
    tray_icon_holder["icon"] = tray_icon

    tray_thread = threading.Thread(target=tray_icon.run, daemon=True)
    tray_thread.start()

    updater_thread = threading.Thread(target=updater_loop, daemon=True)
    updater_thread.start()

    if is_example_config(initial_config):
        def prompt_example_config():
            messagebox.showinfo(
                "Configuration Required",
                "Example configuration detected.\n"
                "Please adjust your Cloudflare configuration to start updating DNS records.",
                parent=root,
            )
            config_window.open()

        root.after(150, prompt_example_config)

    try:
        root.mainloop()
    finally:
        stop_event.set()
        wake_event.set()
        try:
            tray_icon.stop()
        except Exception:
            pass
        try:
            root.destroy()
        except tk.TclError:
            pass


if __name__ == "__main__":
    main()
