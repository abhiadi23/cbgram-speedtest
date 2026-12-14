"""cbgram speed test bot.

Send it any file: it downloads it with cbgram and tells you the speed. Switch the route with /mode to
compare the same file through N_m3u8DL-RE (the bridge) and through the plain Rust engine.
"""
import asyncio
import logging
import os
import threading
import time

os.environ.setdefault("CBGRAM_LOGS", "all")  # shows the transfer stats line (reconnects, pace_end ...)
# Telegram resets a client that opens more than about 4 connections ("Connection reset by peer"), and every
# N_m3u8DL-RE thread is one bridge job with its own connection. So: few threads (= connections), and many chunk
# requests in flight on each connection, which is what covers the long round trip to a far datacenter.
os.environ.setdefault("CBGRAM_NRE_THREADS", "4")          # = Telegram connections
os.environ.setdefault("CBCRYPTO_BRIDGE_MAX_JOBS", "4")    # same number as the threads
os.environ.setdefault("CBGRAM_BRIDGE_CONNS", "1")         # one connection per job
os.environ.setdefault("CBGRAM_DL_WORKERS_BOT", "8")       # chunk requests in flight on each connection
os.environ.setdefault("N_M3U8DL_RE_BLOCK_MIB", "8")       # block per ranged request: needs the fork patch (>= v0.1.1);
                                                          # the old 2 MiB block leaves room for only 2 in flight

from pyrogram import Client, core_transfer, downloader_binary, filters, nre_bridge  # noqa: E402  (cbgram installs the `pyrogram` package)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ.get("OWNER_ID", 0))        # 0 = anyone may use the bot
DIR = os.environ.get("DOWNLOAD_DIR", "downloads")
MIB = 1024 * 1024
ENGINE_ONLY = 1 << 62                                  # MIN_BYTES this big sends every file to the Rust engine

app = Client("speedtest", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN, workdir=".")


def route_name() -> str:
    if nre_bridge.MIN_BYTES >= ENGINE_ONLY:
        return "Rust engine (no N_m3u8DL-RE)"
    return f"N_m3u8DL-RE bridge, {nre_bridge.THREADS} threads"


def media_of(msg):
    return msg.document or msg.video or msg.audio or msg.animation or msg.voice


def allowed(msg) -> bool:
    return not OWNER_ID or (msg.from_user and msg.from_user.id == OWNER_ID)


class Meter:
    """Progress callback: edits one status message and records the speed.

    It is a plain (sync) callable on purpose: cbgram runs a non-coroutine callback in a worker thread, so an
    ``async def __call__`` was never awaited and the speed stayed at 0. Edits are handed back to the event loop.
    """

    def __init__(self, status, label, loop):
        self.status, self.label, self.loop = status, label, loop
        self.t0 = time.perf_counter()
        self.last_t, self.last_b, self.last_edit = self.t0, 0, 0.0
        self.peak = 0.0
        self.speed = 0.0

    async def _edit(self, text):
        try:
            await self.status.edit_text(text)
        except Exception:
            pass

    def __call__(self, current, total):
        now = time.perf_counter()
        if now - self.last_t >= 1.0:
            self.speed = (current - self.last_b) / (now - self.last_t) / MIB
            self.peak = max(self.peak, self.speed)
            self.last_t, self.last_b = now, current
        if now - self.last_edit >= 3.0 and total:
            self.last_edit = now
            text = (f"{self.label}\n{current / MIB:.0f} / {total / MIB:.0f} MiB "
                    f"({current * 100 / total:.1f}%)\nSpeed: {self.speed:.1f} MiB/s")
            asyncio.run_coroutine_threadsafe(self._edit(text), self.loop)


async def run_once(client, msg, status, label):
    """Download the file in ``msg`` once; return (path, size_bytes, seconds, peak MiB/s)."""
    meter = Meter(status, label, asyncio.get_running_loop())
    t = time.perf_counter()
    path = await client.download_media(msg, file_name=f"{DIR}/", progress=meter)
    secs = time.perf_counter() - t
    size = os.path.getsize(path) if path and os.path.exists(path) else 0
    if path and os.path.exists(path):
        os.remove(path)
    return size, secs, meter.peak


def line(label, size, secs, peak):
    avg = size / secs / MIB if secs else 0
    return f"{label}\n  {size / MIB:.0f} MiB in {secs:.1f}s = {avg:.1f} MiB/s average, {peak:.1f} MiB/s peak"


@app.on_message(filters.command("start"))
async def start(client, msg):
    await msg.reply_text(
        "Send me a file and I will download it and show the speed.\n\n"
        "/mode nre - download through N_m3u8DL-RE (the bridge)\n"
        "/mode engine - download with the plain Rust engine\n"
        "/threads N - pieces in flight for N_m3u8DL-RE (1-64)\n"
        "/ab - reply to a file: download it both ways and compare\n"
        "/status - show current settings\n\n"
        f"Now: {route_name()}"
    )


@app.on_message(filters.command("status"))
async def status_cmd(client, msg):
    await msg.reply_text(f"Route: {route_name()}\nSegment: {nre_bridge.SEGMENT // MIB} MiB")


@app.on_message(filters.command("mode"))
async def mode_cmd(client, msg):
    if not allowed(msg):
        return
    arg = (msg.command[1] if len(msg.command) > 1 else "").lower()
    if arg not in ("nre", "engine"):
        return await msg.reply_text("Use /mode nre or /mode engine")
    nre_bridge.MIN_BYTES = 0 if arg == "nre" else ENGINE_ONLY
    await msg.reply_text(f"Route: {route_name()}")


@app.on_message(filters.command("threads"))
async def threads_cmd(client, msg):
    if not allowed(msg):
        return
    try:
        n = int(msg.command[1])
        assert 1 <= n <= 64
    except Exception:
        return await msg.reply_text("Use /threads 1 to 64")
    nre_bridge.THREADS = n
    note = ""
    if n > 16:
        note = "\n\nN_m3u8DL-RE uses at most 16 threads for a plain file, so more than 16 changes nothing."
    elif n > 4:
        note = (f"\n\nWarning: every thread opens its own Telegram connection, so {n} threads means {n} connections. "
                "Above about 4 Telegram may answer with 'Connection reset by peer'.")
    try:
        cap = core_transfer.cbcrypto.bridge_jobs()[1]
        if n > cap:
            note += (f"\n\nWarning: the bridge runs {cap} jobs at once, so {n - cap} of the {n} threads get 503 "
                    f"and wait. Restart the bot with CBCRYPTO_BRIDGE_MAX_JOBS={n} (about 12 MiB RAM per job).")
    except Exception:
        pass
    await msg.reply_text(f"Route: {route_name()}{note}")


@app.on_message(filters.command("ab"))
async def ab_cmd(client, msg):
    if not allowed(msg) or not msg.reply_to_message or not media_of(msg.reply_to_message):
        return await msg.reply_text("Reply to a file with /ab")
    target = msg.reply_to_message
    status = await msg.reply_text("Running A/B test...")
    old = nre_bridge.MIN_BYTES
    out = []
    try:
        for label, min_bytes in (("Rust engine", ENGINE_ONLY), (f"N_m3u8DL-RE ({nre_bridge.THREADS} threads)", 0)):
            nre_bridge.MIN_BYTES = min_bytes
            await status.edit_text("\n\n".join(out + [f"Testing {label}..."]))
            size, secs, peak = await run_once(client, target, status, label)
            out.append(line(label, size, secs, peak))
        await status.edit_text("\n\n".join(out))
    except Exception as e:
        await status.edit_text("\n\n".join(out + [f"Failed: {e!r}"]))
    finally:
        nre_bridge.MIN_BYTES = old


@app.on_message((filters.document | filters.video | filters.audio | filters.animation | filters.voice))
async def on_file(client, msg):
    if not allowed(msg):
        return
    status = await msg.reply_text(f"Starting: {route_name()}")
    label = route_name()
    try:
        size, secs, peak = await run_once(client, msg, status, label)
        await status.edit_text(line(label, size, secs, peak))
    except Exception as e:
        await status.edit_text(f"Failed: {e!r}")


def warm_up():
    """Fetch N_m3u8DL-RE at boot, so the first file after a restart is not slowed by the download of the program
    (Heroku wipes its disk on every restart, so it would otherwise be fetched again each time)."""
    try:
        path = asyncio.run(downloader_binary.ensure_binary())
        logging.info("N_m3u8DL-RE ready: %s", path)
    except Exception as e:
        logging.warning("N_m3u8DL-RE warm-up failed (it will be fetched on first use): %r", e)


if __name__ == "__main__":
    os.makedirs(DIR, exist_ok=True)
    threading.Thread(target=warm_up, daemon=True).start()
    app.run()
