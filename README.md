# Telegram LinkedIn Profile Extractor

Paste a Telegram channel/group username or link to extract unique LinkedIn profile URLs and short message previews; for channels, the script uses linked discussion chats when available.

## What it does

This script logs in with Telethon (QR login supported), resolves a target channel or group, scans messages for LinkedIn links, and keeps a deduplicated output in CSV and TXT files.

- Scans a Telegram channel/group (or linked discussion chat) for messages containing `linkedin` (you can add more search terms to the `SEARCH_TERMS` variable in the script).
- Extracts LinkedIn URLs from both plain text and message entities.
- Keeps only profile URLs (`linkedin.com/in/...` only).
- Writes merged deduplicated results to `output/linkedin_profiles_unique.csv` and `output/linkedin_profiles_unique.txt`.

## Requirements

- Python 3.10+ (recommended)
- Telegram API credentials (`API_ID`, `API_HASH`) from [my.telegram.org](https://my.telegram.org)

Install dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

## Setup

Create a `.env` file in the project root:

```env
API_ID=123456
API_HASH=your_api_hash_here
```

## Usage

Run:

```bash
python3 extract_linkedin_profiles.py <username_or_t.me_link>
```

Examples:

```bash
python3 extract_linkedin_profiles.py chat_username
python3 extract_linkedin_profiles.py @chat_username
python3 extract_linkedin_profiles.py https://t.me/chat_username
```

On first run, the script generates a QR code image (`tg_login_qr.png`) for Telegram login and creates a local session file (`*.session`) after authorization.

## Output

- `output/linkedin_profiles_unique.csv` contains message metadata and profile links.
- `output/linkedin_profiles_unique.txt` contains one unique profile URL per line.
- If you run it more than once, the script will merge new findings with existing ones. Only unique profiles are saved.
