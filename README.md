# Cloudflare Dynamic IP Updater (with system tray support)
A Python script to automatically update Cloudflare DNS records with your dynamic IP, supporting proxy toggling, IPv4/IPv6, and multiple records.
It runs in the background, outputs its logs to `debug.log`, and can be configured or exited from its icon in the system tray.

## Features
- Automatically fetches the current public IPv4 and IPv6 addresses using the `ipify` service.
- Dynamically retrieves DNS record IDs from Cloudflare, removing manual setup requirements.
- Updates multiple DNS records based on configuration.
- Supports enabling or disabling Cloudflare Proxy (`proxied` option) for each record.
- Runs continuously, checking for IP changes at regular intervals.
- Includes a simple configuration window accessible from the system tray icon to add, edit, or remove records.

## Requirements
- Python 3.7 or higher
- `requests` library
- `pillow` library
- `pystray` library

## Setup Instructions

### 1. Clone the Repository
```bash
git clone https://github.com/yourusername/cloudflare-dynamic-ip-updater.git
cd cloudflare-dynamic-ip-updater
```

### 2. Install Dependencies
Install the required Python libraries:
```bash
pip install -r requirements.txt
```

### 3. Configure Your Records
On first run, an example `config.json` file is created automatically and the configuration window opens so you can enter your details. You can also open the configuration window at any time from the system tray icon, or edit `config.json` directly:
```json
{
    "records": [
        {
            "api_token": "your_api_token",
            "zone_id": "your_zone_id",
            "record_name": "example.com",
            "proxied": true
        }
    ]
}
```
**api_token:** Your Cloudflare API Token with permissions for DNS Zone and DNS Records.<br>
**zone_id:** The Zone ID of your domain in Cloudflare.<br>
**record_name:** The DNS record (e.g., example.com or sub.example.com).<br>
**proxied:** true to enable Cloudflare Proxy, false to disable it.<br>

### 4. Run the Script
Run the script to start updating your DNS records:
```bash
python main.py
```
The script will fetch your current public IP and update the specified DNS records if the IP changes.

### 5. Run Continuously
Compile the script using pyinstaller or download the latest executable from the releases page, and put it inside `shell:Startup` (the Startup folder).

---
## Configuration Example
`config.json`:
```json
{
    "records": [
        {
            "api_token": "your_api_token",
            "zone_id": "your_zone_id",
            "record_name": "example.com",
            "proxied": true
        },
        {
            "api_token": "another_api_token",
            "zone_id": "another_zone_id",
            "record_name": "sub.example.com",
            "proxied": false
        }
    ]
}
```
