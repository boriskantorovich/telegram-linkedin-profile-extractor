import asyncio
import csv
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import qrcode
from dotenv import load_dotenv
from telethon import TelegramClient

load_dotenv()

# Telegram API credentials from environment (required for Telethon).
API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]

# Field names for the CSV output file.
FIELDNAMES = ["message_id", "date", "sender", "link", "text_preview"]

from telethon.errors import (
    SessionPasswordNeededError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)
from telethon.tl.functions.channels import GetFullChannelRequest

# Terms to search for in the discussion chat; messages containing these are scanned for links.
SEARCH_TERMS = ["linkedin"]

# Directory where output files are written; created if missing.
OUT_DIR = Path("output")
OUT_DIR.mkdir(exist_ok=True)

# Path to the CSV file listing unique LinkedIn profiles with message metadata.
CSV_PATH = OUT_DIR / "linkedin_profiles_unique.csv"
# Path to the plain-text file with one LinkedIn profile URL per line.
TXT_PATH = OUT_DIR / "linkedin_profiles_unique.txt"

# Regex that matches LinkedIn URLs (any subdomain, with or without www) in text.
LINKEDIN_RE = re.compile(
    r"https?://(?:[a-z]{2,3}\.)?(?:www\.)?linkedin\.com/[^\s<>\]\"')]+",
    re.IGNORECASE,
)


def normalize_linkedin_url(url: str) -> str:
    # Trim whitespace and trailing punctuation that might be outside the URL.
    url = url.strip().rstrip(".,;:!?)]}>\"'")
    # Parse into scheme, netloc, path, etc., for consistent lowercasing and path normalization.
    parts = urlsplit(url)
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), "", "")
    )


def is_profile_url(url: str) -> bool:
    # Lowercase copy for case-insensitive check; /in/ indicates a profile page.
    u = url.lower()
    return "linkedin.com/in/" in u


def extract_links_from_text(text: str) -> list[str]:
    """Extract and normalize all LinkedIn URLs found in plain message text."""
    if not text:
        return []
    # m is each regex match; m.group(0) is the full matched URL string.
    return [normalize_linkedin_url(m.group(0)) for m in LINKEDIN_RE.finditer(text)]


def extract_links_from_entities(msg) -> list[str]:
    """Extract LinkedIn URLs from message entities (e.g. link previews, inline links)."""
    links = []  # Accumulated normalized LinkedIn URLs from entities.
    # getattr(obj, "attr", default): get object's attribute; if missing, return default (avoids AttributeError on optional Telegram fields).
    entities = getattr(msg, "entities", None) or []  # Message entities (links, mentions, etc.).
    for ent in entities:
        maybe_url = getattr(ent, "url", None)  # Entity may have a URL (e.g. MessageEntityTextUrl).
        if maybe_url and "linkedin.com/" in maybe_url.lower():
            links.append(normalize_linkedin_url(maybe_url))
    return links


async def login_with_qr(client: TelegramClient):
    """Connect and authorize via QR or existing session; prompt for 2FA if needed."""
    await client.connect()

    if await client.is_user_authorized():
        me = await client.get_me()  # Current user (self) when already logged in.
        print(f"Already logged in as: {getattr(me, 'first_name', None) or '?'} ({getattr(me, 'id', None)})")
        return

    qr = await client.qr_login()  # QR login flow; contains url and expires.
    print("QR URL:", qr.url)
    print("Expires at:", qr.expires)

    img = qrcode.make(qr.url)  # PIL Image of the QR code for scanning on phone.
    # type: ignore[arg-type]: tell the type checker to skip "argument type" errors on this line (e.g. stub expects Path, we pass str).
    img.save("tg_login_qr.png")  # type: ignore[arg-type]
    print("Saved tg_login_qr.png")
    print("Phone: Telegram -> Settings -> Devices -> Link Desktop Device")

    try:
        user = await qr.wait()  # Resolved user after successful QR scan (or 2FA).
    except SessionPasswordNeededError:
        pw = input("Telegram 2FA password: ")  # User's cloud password when 2FA is enabled.
        user = await client.sign_in(password=pw)

    print(f"Logged in as: {getattr(user, 'first_name', None) or '?'} ({getattr(user, 'id', None)})")


async def resolve_discussion_entity(client: TelegramClient, target: str):
    """Resolve channel/group from username or t.me link; use linked discussion chat if present."""
    # In Telegram/Telethon, "entity" = any referenceable thing: User, Chat, Channel, etc. Here it's the channel/supergroup for target.
    entity = await client.get_entity(target)

    print()
    print("Resolved entity:")
    print("  title:   ", getattr(entity, "title", None) or getattr(entity, "first_name", None))
    print("  username:", getattr(entity, "username", None))
    print("  class:   ", entity.__class__.__name__)
    print()

    discussion_entity = entity  # Will be swapped to linked discussion group if available.

    try:
        full = await client(GetFullChannelRequest(entity))  # type: ignore[arg-type]  # Full channel info including linked chat.
        full_chat = getattr(full, "full_chat", None)  # FullChat with linked_chat_id for discussion.
        linked_chat_id = getattr(full_chat, "linked_chat_id", None) if full_chat else None  # ID of linked discussion group, or None.

        if linked_chat_id is not None:
            for ch in getattr(full, "chats", []) or []:  # ch: one of the chats in the response.
                if ch.id == linked_chat_id:
                    discussion_entity = ch  # Use the linked discussion group for scanning.
                    break
    except Exception as e:  # e: exception if channel has no linked chat or request fails.
        print("Could not get linked discussion group, using original entity.")
        print("Reason:", e)

    print("Using entity for scanning:")
    print(
        "  title:   ",
        getattr(discussion_entity, "title", None)
        or getattr(discussion_entity, "first_name", None),
    )
    print("  username:", getattr(discussion_entity, "username", None))
    print("  class:   ", discussion_entity.__class__.__name__)
    print()

    return discussion_entity


def save_merged_profiles(
    unique_profiles: set[str],
    rows_by_link: dict[str, dict[str, str]],
) -> None:
    """Load existing CSV (if any), merge with this run's profiles, write CSV and TXT. Overwrites both files with the merged list (no duplicate links). If CSV/TXT don't exist, they are created."""
    existing_links: set[str] = set()
    existing_rows: dict[str, dict[str, str]] = {}
    if CSV_PATH.exists():  # If no CSV yet, we start with empty existing data and create files on write.
        with CSV_PATH.open("r", newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                link = row.get("link")
                if link:
                    existing_links.add(link)
                    existing_rows[link] = row

    all_links = existing_links | unique_profiles
    merged_rows = {
        link: existing_rows.get(link) or rows_by_link[link]
        for link in all_links
    }

    if not merged_rows:
        print("No LinkedIn /in/ profile links found.")
        return

    with CSV_PATH.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        for link in sorted(merged_rows):
            writer.writerow(merged_rows[link])

    # TXT overwritten with same merged list so it stays in sync with CSV.
    with TXT_PATH.open("w", encoding="utf-8") as f:
        for link in sorted(merged_rows):
            f.write(link + "\n")

    new_count = len(unique_profiles - existing_links)
    print(f"Saved CSV: {CSV_PATH} (total profiles: {len(merged_rows)}, new this run: {new_count})")
    print(f"Saved TXT: {TXT_PATH}")


async def main():
    """Resolve target channel/group, scan discussion for LinkedIn links, write CSV and TXT."""
    if len(sys.argv) < 2:
        print("Usage:")
        print("  python extract_linkedin_profiles.py <username_or_t.me_link>")
        print()
        print("Examples:")
        print("  python extract_linkedin_profiles.py chat_username")
        print("  python extract_linkedin_profiles.py @chat_username")
        print("  python extract_linkedin_profiles.py https://t.me/chat_username")
        return

    target = sys.argv[1]  # Channel/group: username, @username, or t.me/... link.
    client = TelegramClient("extract_linkedin_profiles", API_ID, API_HASH)  # Session name and API credentials.

    await login_with_qr(client)

    try:
        discussion_entity = await resolve_discussion_entity(client, target)  # Channel or linked discussion group to scan.
    except (UsernameNotOccupiedError, UsernameInvalidError) as e:  # e: error when target is invalid or doesn't exist.
        print(f"Could not resolve target: {target}")
        print(f"Error: {e}")
        await client.disconnect()  # type: ignore[misc]
        return
    except Exception as e:  # e: any other error while resolving.
        print(f"Unexpected error resolving target: {e}")
        await client.disconnect()  # type: ignore[misc]
        return

    print("Searching discussion chat for LinkedIn-related messages...")
    print()

    scanned = 0  # Total number of messages scanned (deduplicated by id across terms).
    messages_with_profile_links = 0  # Count of messages that contain at least one LinkedIn /in/ URL.
    seen_message_ids = set()  # Message IDs already processed (same message can match multiple terms).
    unique_profiles = set()  # Unique normalized LinkedIn profile URLs found.
    rows_by_link = {}  # Map profile URL -> dict of message_id, date, sender, link, text_preview for CSV.

    for term in SEARCH_TERMS:  # term: search phrase (e.g. "linkedin") for iter_messages.
        print(f"Searching for term: {term}")

        async for msg in client.iter_messages(discussion_entity, limit=None, search=term):  # type: ignore[arg-type]  # msg: each message matching the search.
            if msg.id in seen_message_ids:
                continue
            seen_message_ids.add(msg.id)

            scanned += 1
            text = msg.message or ""  # Raw message body (plain text).

            # set(...) deduplicates: same URL from text + entities appears once (no duplicate entries).
            all_links = set(extract_links_from_text(text) + extract_links_from_entities(msg))
            profile_links = sorted(link for link in all_links if is_profile_url(link))  # Only /in/ profile URLs, sorted for stable output.

            if not profile_links:
                continue

            messages_with_profile_links += 1

            sender_name = "unknown"  # Display name for the message sender in CSV.
            try:
                sender = await msg.get_sender()  # User or channel that sent the message.
                if sender:
                    sender_name = (
                        getattr(sender, "username", None)
                        or getattr(sender, "first_name", None)
                        or getattr(sender, "title", None)
                        or "unknown"
                    )
            except Exception:
                # get_sender() can fail (e.g. sender left, deleted account). Keep "unknown"; don't abort the scan.
                pass

            for link in profile_links:  # link: single LinkedIn profile URL from this message.
                if link not in unique_profiles:
                    unique_profiles.add(link)
                    rows_by_link[link] = {  # First occurrence of this profile; store for CSV row.
                        "message_id": msg.id,
                        "date": str(msg.date),
                        "sender": sender_name,
                        "link": link,
                        "text_preview": text[:300].replace("\n", " "),  # First 300 chars, newlines → space, for CSV readability.
                    }

            if scanned % 200 == 0:
                print(
                    f"Progress: scanned={scanned}, "
                    f"messages_with_profile_links={messages_with_profile_links}, "
                    f"unique_profiles={len(unique_profiles)}"
                )

        print(
            f"Done term '{term}': "
            f"scanned={scanned}, "
            f"messages_with_profile_links={messages_with_profile_links}, "
            f"unique_profiles={len(unique_profiles)}"
        )
        print()

    print("========== SUMMARY ==========")
    print("Matched messages scanned:    ", scanned)
    print("Messages with /in/ profiles: ", messages_with_profile_links)
    print("Unique LinkedIn profiles:    ", len(unique_profiles))
    print()

    save_merged_profiles(unique_profiles, rows_by_link)

    await client.disconnect()  # type: ignore[misc]


if __name__ == "__main__":
    asyncio.run(main())
