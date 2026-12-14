# cbgram-speedtest

A tiny bot to measure Telegram download speed with cbgram. Send it a file, it downloads it and shows
the speed. It can run the same file through two routes so you can compare:

- `/mode nre`: Telegram -> cbgram bridge -> N_m3u8DL-RE (your fork) -> file
- `/mode engine`: Telegram -> cbgram's Rust engine -> file (no N_m3u8DL-RE)

## Run
```bash
pip install -r requirements.txt
cp .env.example .env     # fill API_ID, API_HASH, BOT_TOKEN, OWNER_ID
set -a; . ./.env; set +a
python3 bot.py
```

## Commands
`/mode nre|engine`, `/threads 1-16`, `/ab` (reply to a file: runs both routes), `/status`.

## Reading the result
- Both routes the same speed: the limit is Telegram or cbgram's pacer, not the bridge.
- `nre` faster: the bridge helps.
- Try `CBGRAM_DL_ADAPTIVE=1`, `CBGRAM_DL_TARGET_MAX=48` etc. (see pyrogram/core_transfer.py in cbgram).
  Watch the log for FloodWait and the line with `pace_end`.
