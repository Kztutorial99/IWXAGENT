#!/usr/bin/env python3
import base64
import html
import json
import mimetypes
import os
import re
import shlex
import sys
import threading
import time
import traceback
from pathlib import Path

import requests
from e2b import Sandbox

BASE_DIR = Path(__file__).resolve().parent
STATE_PATH = BASE_DIR / "state.json"
INSTRUCTIONS_PATH = BASE_DIR / "AGENTS.md"
SANDBOX_CWD = "/home/user"
UPLOAD_DIR = "/home/user/uploads"


def env(name, default=""):
    v = os.environ.get(name)
    return v if v is not None and v != "" else default


def env_int(name, default):
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


def env_bool(name, default):
    v = os.environ.get(name)
    if v is None:
        return default
    return v.lower() in ("1", "true", "yes", "on")


CFG = {
    "bot_token": env("TG_BOT_TOKEN"),
    "e2b_template": env("E2B_TEMPLATE", "opencode"),
    "sbx_timeout": env_int("E2B_TIMEOUT", 900),
    "cmd_timeout": env_int("CMD_TIMEOUT", 180),
    "default_model": env("OC_MODEL", "opencode/big-pickle"),
    "auto": env_bool("OC_AUTO", True),
    "max_recv_mb": env_int("MAX_RECV_MB", 20),
    "max_send_mb": env_int("MAX_SEND_MB", 50),
}


def read_instructions():
    try:
        return INSTRUCTIONS_PATH.read_text(encoding="utf-8")
    except OSError:
        return None


INSTRUCTIONS = read_instructions()

MODEL_ALIASES = {
    "bigpickle": "opencode/big-pickle",
    "big-pickle": "opencode/big-pickle",
    "pickle": "opencode/big-pickle",
    "deepseek": "opencode/deepseek-v4.1-flash-free",
    "deepseek-free": "opencode/deepseek-v4.1-flash-free",
    "flash": "opencode/deepseek-v4.1-flash-free",
}

if not CFG["bot_token"] or "PASTE" in CFG["bot_token"]:
    sys.exit("[-] TG_BOT_TOKEN belum diisi.")
if not env("E2B_API_KEY"):
    sys.exit("[-] E2B_API_KEY belum diisi.")

TG = f"https://api.telegram.org/bot{CFG['bot_token']}"

ALLOWED = {int(x) for x in env("TG_ALLOWED_IDS", "").replace(" ", "").split(",")
           if x.strip().lstrip("-").isdigit()}
OWNER = env_int("TG_OWNER_ID", 0)
ENABLE_SHELL = env_bool("OC_ENABLE_SHELL", False)

state_lock = threading.Lock()


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {"sandbox_id": None, "sessions": {}, "models": {}}


def save_state():
    try:
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(STATE, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_PATH)
    except OSError:
        pass


STATE = load_state()


class SandboxRunner:
    def __init__(self):
        self.lock = threading.Lock()
        self.seeded = set()

    def _seed_instructions(self, sbx):
        if INSTRUCTIONS is None or sbx.sandbox_id in self.seeded:
            return
        try:
            sbx.files.write(f"{SANDBOX_CWD}/AGENTS.md", INSTRUCTIONS)
            self.seeded.add(sbx.sandbox_id)
            log(f"[SBX] AGENTS.md terpasang ({len(INSTRUCTIONS)} B) di {SANDBOX_CWD}")
        except Exception as e:
            log(f"[SBX] gagal pasang AGENTS.md: {e!r}")

    def _connect_or_create(self):
        sid = STATE.get("sandbox_id")
        if sid:
            try:
                sbx = Sandbox.connect(sid, timeout=CFG["sbx_timeout"])
                log(f"[SBX] connect {sid}")
                self._seed_instructions(sbx)
                return sbx
            except Exception as e:
                log(f"[SBX] connect gagal ({e!r}), bikin baru")
                STATE["sandbox_id"] = None
                STATE["sessions"] = {}
                save_state()

        sbx = Sandbox.create(
            CFG["e2b_template"],
            timeout=CFG["sbx_timeout"],
            lifecycle={"on_timeout": "pause"},
        )
        STATE["sandbox_id"] = sbx.sandbox_id
        STATE["sessions"] = {}
        save_state()
        log(f"[SBX] created {sbx.sandbox_id} template={CFG['e2b_template']}")
        self._seed_instructions(sbx)
        return sbx

    def run(self, command: str):
        with self.lock:
            sbx = self._connect_or_create()
            try:
                sbx.set_timeout(CFG["sbx_timeout"])
            except Exception:
                pass
            return sbx.commands.run(f"cd {SANDBOX_CWD} && {command}",
                                    timeout=CFG["cmd_timeout"])

    def upload(self, remote_path: str, data: bytes):
        with self.lock:
            sbx = self._connect_or_create()
            try:
                sbx.set_timeout(CFG["sbx_timeout"])
            except Exception:
                pass
            parent = os.path.dirname(remote_path)
            if parent:
                try:
                    sbx.files.make_dir(parent)
                except Exception:
                    pass
            try:
                sbx.files.write(remote_path, data)
            except Exception:
                b64_path = remote_path + ".b64"
                sbx.files.write(b64_path, base64.b64encode(data).decode("ascii"))
                q = shlex.quote
                res = sbx.commands.run(
                    f"base64 -d {q(b64_path)} > {q(remote_path)} && rm -f {q(b64_path)}",
                    timeout=CFG["cmd_timeout"])
                if res.exit_code != 0:
                    raise RuntimeError((res.stderr or "gagal tulis file").strip())

    def download(self, remote_path: str) -> bytes:
        with self.lock:
            sbx = self._connect_or_create()
            try:
                sbx.set_timeout(CFG["sbx_timeout"])
            except Exception:
                pass
            try:
                data = sbx.files.read(remote_path, format="bytes")
                if isinstance(data, str):
                    data = data.encode("utf-8")
                return data
            except Exception:
                pass
            res = sbx.commands.run(f"base64 -w0 {shlex.quote(remote_path)}",
                                   timeout=CFG["cmd_timeout"])
            if res.exit_code != 0:
                raise RuntimeError((res.stderr or "gagal baca file").strip())
            return base64.b64decode(res.stdout)


SBX = SandboxRunner()


def tg_call(method: str, http_timeout: float = 45, **params):
    for attempt in range(3):
        try:
            r = requests.post(
                f"{TG}/{method}",
                data={k: v for k, v in params.items() if v is not None},
                timeout=http_timeout,
            )
            data = r.json()
            if data.get("ok"):
                return data.get("result")
            desc = data.get("description", "")
            log(f"[TG ERR] {method}: {data.get('error_code')} {desc}")
            if "retry after" in desc.lower():
                time.sleep(3)
                continue
            return None
        except requests.RequestException as e:
            log(f"[TG NET] {method}: {e}")
            time.sleep(2 * (attempt + 1))
        except ValueError:
            log(f"[TG JS] {method}: respons bukan JSON")
            return None
    return None


def split_message(text: str, limit: int = 4000) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for line in text.splitlines(keepends=True):
        if len(cur) + len(line) > limit:
            if cur:
                chunks.append(cur)
            cur = ""
            while len(line) > limit:
                chunks.append(line[:limit])
                line = line[limit:]
        cur += line
    if cur:
        chunks.append(cur)
    return chunks or [text[:limit]]


def send(chat_id: int, text: str):
    for part in split_message(text):
        res = tg_call("sendMessage", chat_id=chat_id, text=part, parse_mode="HTML",
                      disable_web_page_preview="true")
        if res is None:
            tg_call("sendMessage", chat_id=chat_id, text=part,
                    disable_web_page_preview="true")


def send_typing(chat_id: int):
    tg_call("sendChatAction", chat_id=chat_id, action="typing")


def is_allowed(user_id: int) -> bool:
    return not ALLOWED or user_id in ALLOWED


def ext_from_mime(mime: str) -> str:
    if not mime:
        return ""
    ext = mimetypes.guess_extension(mime.split(";")[0].strip())
    if not ext or ext == ".bin":
        return ""
    return ext


def safe_name(name, fallback):
    name = (name or "").strip().replace("\\", "/").split("/")[-1]
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._-")
    return name or fallback


def pick_attachment(msg: dict):
    if msg.get("document"):
        d = msg["document"]
        uid = d.get("file_unique_id", "doc")
        return (d["file_id"],
                safe_name(d.get("file_name"),
                          f"document_{uid}{ext_from_mime(d.get('mime_type'))}"),
                int(d.get("file_size") or 0), "document", d.get("mime_type"))
    if msg.get("photo"):
        p = msg["photo"][-1]
        return (p["file_id"], f"photo_{p.get('file_unique_id', 'x')}.jpg",
                int(p.get("file_size") or 0), "photo", "image/jpeg")
    if msg.get("video"):
        v = msg["video"]
        uid = v.get("file_unique_id", "vid")
        return (v["file_id"],
                safe_name(v.get("file_name"), f"video_{uid}.mp4"),
                int(v.get("file_size") or 0), "video", v.get("mime_type"))
    if msg.get("audio"):
        a = msg["audio"]
        uid = a.get("file_unique_id", "aud")
        return (a["file_id"],
                safe_name(a.get("file_name"),
                          f"audio_{uid}{ext_from_mime(a.get('mime_type')) or '.mp3'}"),
                int(a.get("file_size") or 0), "audio", a.get("mime_type"))
    if msg.get("voice"):
        v = msg["voice"]
        return (v["file_id"], f"voice_{v.get('file_unique_id', 'x')}.ogg",
                int(v.get("file_size") or 0), "voice", v.get("mime_type"))
    if msg.get("video_note"):
        v = msg["video_note"]
        return (v["file_id"], f"vnote_{v.get('file_unique_id', 'x')}.mp4",
                int(v.get("file_size") or 0), "video_note", "video/mp4")
    if msg.get("animation"):
        a = msg["animation"]
        uid = a.get("file_unique_id", "anim")
        return (a["file_id"],
                safe_name(a.get("file_name"), f"anim_{uid}.mp4"),
                int(a.get("file_size") or 0), "animation", a.get("mime_type"))
    if msg.get("sticker"):
        s = msg["sticker"]
        return (s["file_id"], f"sticker_{s.get('file_unique_id', 'x')}.webp",
                int(s.get("file_size") or 0), "sticker", s.get("mime_type"))
    return None


def download_telegram_file(file_id: str):
    info = tg_call("getFile", file_id=file_id)
    if not info or not info.get("file_path"):
        return None, "getFile gagal (file mungkin >20MB atau kadaluarsa)"
    file_path = info["file_path"]
    url = f"https://api.telegram.org/file/bot{CFG['bot_token']}/{file_path}"
    try:
        r = requests.get(url, timeout=120)
        r.raise_for_status()
        return r.content, None
    except requests.RequestException as e:
        return None, str(e)


def tg_send_document(chat_id: int, filename: str, data: bytes, caption: str = "") -> bool:
    try:
        r = requests.post(
            f"{TG}/sendDocument",
            data={"chat_id": chat_id, "caption": caption},
            files={"document": (filename, data)},
            timeout=180,
        )
        j = r.json()
        if j.get("ok"):
            return True
        log(f"[TG ERR] sendDocument: {j.get('error_code')} {j.get('description')}")
    except (requests.RequestException, ValueError) as e:
        log(f"[TG NET] sendDocument: {e}")
    return False


def parse_opencode(stdout: str):
    texts, sid = [], None
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        sid = ev.get("sessionID") or sid
        part = ev.get("part") or {}
        if ev.get("type") == "text" and part.get("type") == "text":
            t = part.get("text")
            if t:
                texts.append(t)
    return "\n".join(texts).strip(), sid


def get_model(chat_id: int) -> str:
    with state_lock:
        return STATE["models"].get(str(chat_id), CFG["default_model"])


def set_model(chat_id: int, model: str):
    with state_lock:
        STATE["models"][str(chat_id)] = model
        save_state()


def get_session(chat_id: int):
    with state_lock:
        return STATE["sessions"].get(str(chat_id))


def set_session(chat_id: int, sid, clear=False):
    with state_lock:
        if clear or sid is None:
            STATE["sessions"].pop(str(chat_id), None)
        else:
            STATE["sessions"][str(chat_id)] = sid
        save_state()


def build_cmd(chat_id: int, prompt: str, with_session=True):
    cmd = ["opencode", "run", "--format", "json"]
    if CFG["auto"]:
        cmd.append("--auto")
    cmd += ["-m", get_model(chat_id)]
    sid = get_session(chat_id) if with_session else None
    if sid:
        cmd += ["--session", sid]
    cmd.append(prompt)
    return " ".join(shlex.quote(c) for c in cmd)


def run_opencode(chat_id: int, prompt: str) -> str:
    try:
        res = SBX.run(build_cmd(chat_id, prompt))
    except Exception as e:
        log(f"[SBX ERR] {e!r}")
        return f"⚠️ Sandbox error: {html.escape(str(e))}"

    reply, new_sid = parse_opencode(res.stdout)

    if not reply and get_session(chat_id) and res.exit_code != 0:
        log("[SBX] sesi lama gagal, ulang tanpa sesi")
        set_session(chat_id, None, clear=True)
        try:
            res = SBX.run(build_cmd(chat_id, prompt, with_session=False))
            reply, new_sid = parse_opencode(res.stdout)
        except Exception as e:
            return f"⚠️ Sandbox error: {html.escape(str(e))}"

    if new_sid:
        set_session(chat_id, new_sid)

    if not reply:
        err = (res.stderr or "").strip()
        reply = (f"⚠️ opencode tidak balas teks (exit={res.exit_code}).\n"
                 f"{err[-700:]}") if err else "⚠️ opencode tidak balas teks."
    return html.escape(reply)


def run_shell_sbx(cmd: str) -> str:
    try:
        res = SBX.run(cmd)
        out = ((res.stdout or "") + (res.stderr or "")).strip()
        return out or "(tanpa output)"
    except Exception as e:
        return f"(error: {e})"


def handle_attachment(chat_id: int, msg: dict, att):
    file_id, name, size, kind, mime = att
    caption = (msg.get("caption") or "").strip()
    limit = CFG["max_recv_mb"] * 1024 * 1024

    if size and size > limit:
        send(chat_id, f"⚠️ File <b>{html.escape(name)}</b> {size/1048576:.1f} MB, "
                      f"batas {CFG['max_recv_mb']} MB.")
        return

    send_typing(chat_id)
    data, err = download_telegram_file(file_id)
    if data is None:
        send(chat_id, f"⚠️ Gagal unduh <b>{html.escape(name)}</b>: {html.escape(str(err))}")
        return
    if len(data) > limit:
        send(chat_id, f"⚠️ File <b>{html.escape(name)}</b> {len(data)/1048576:.1f} MB, "
                      f"batas {CFG['max_recv_mb']} MB.")
        return

    name = safe_name(name, "file.bin")
    mid = msg.get("message_id") or int(time.time())
    remote = f"{UPLOAD_DIR}/{chat_id}/{mid}_{name}"
    try:
        SBX.upload(remote, data)
    except Exception as e:
        log(f"[SBX ERR] upload: {e!r}")
        send(chat_id, f"⚠️ Gagal simpan ke sandbox: {html.escape(str(e))}")
        return

    send(chat_id, f"📥 <b>{html.escape(name)}</b> ({len(data)} B) masuk sandbox:\n"
                  f"<code>{html.escape(remote)}</code>\nMemproses ...")

    prompt = (f"User mengirim file ke sandbox: {remote}\n"
              f"Nama: {name}\nTipe: {kind}" + (f" ({mime})" if mime else "") + "\n")
    prompt += (f"Permintaan user: {caption}" if caption
               else "Periksa isi file ini, lalu jelaskan atau ringkas sesuai permintaan.")
    t0 = time.time()
    reply = run_opencode(chat_id, prompt)
    log(f"[DONE] chat={chat_id} file={name} {time.time()-t0:.1f}s len={len(reply)}")
    send(chat_id, reply)


def handle_message(msg: dict):
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    user = msg.get("from", {})
    user_id = user.get("id")
    text = (msg.get("text") or "").strip()
    att = pick_attachment(msg)

    if not chat_id:
        return
    log(f"[MSG] chat={chat_id} user={user_id} text={text[:80]!r} "
        f"file={att[3] if att else '-'}")
    if not is_allowed(user_id):
        tg_call("sendMessage", chat_id=chat_id,
                text="⛔ Akses ditolak. ID kamu tidak ada di whitelist.")
        return
    if not text and not att:
        return

    if text.startswith("/"):
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/start", "/help"):
            cur = get_model(chat_id)
            send(chat_id,
                 "<b>IWXAGENT Bot</b> — opencode di sandbox E2B\n"
                 "Kirim pesan teks, opencode yang jawab.\n\n"
                 "<b>Kirim file/foto/dokumen</b> → disimpan ke sandbox, langsung diproses. "
                 "Caption jadi instruksinya.\n\n"
                 "<b>Perintah</b>\n"
                 "/model — lihat / ganti model\n"
                 "   <code>/model bigpickle</code>\n"
                 "   <code>/model deepseek</code>\n"
                 "/get &lt;path&gt; — kirim file dari sandbox ke chat\n"
                 "/ls &lt;path&gt; — lihat isi folder sandbox\n"
                 "/reset — sesi opencode baru\n"
                 "/id — user &amp; chat ID\n"
                 "/env — info sandbox\n"
                 "/shell &lt;cmd&gt; — shell di sandbox (owner)\n\n"
                 f"Model aktif: <code>{html.escape(cur)}</code>")
            return

        if cmd == "/model":
            if not arg:
                cur = get_model(chat_id)
                send(chat_id,
                     f"Model aktif: <code>{html.escape(cur)}</code>\n\n"
                     "Ganti:\n"
                     "<code>/model bigpickle</code> → opencode/big-pickle\n"
                     "<code>/model deepseek</code> → opencode/deepseek-v4.1-flash-free")
                return
            key = arg.lower().strip()
            model = MODEL_ALIASES.get(key) or ("opencode/" + key
                                               if not key.startswith("opencode/")
                                               else key)
            set_model(chat_id, model)
            send(chat_id, f"✅ Model diganti ke <code>{html.escape(model)}</code>")
            return

        if cmd == "/reset":
            set_session(chat_id, None, clear=True)
            send(chat_id, "🧹 Sesi opencode baru untuk chat ini.")
            return

        if cmd == "/id":
            send(chat_id, f"user_id: <code>{user_id}</code>\nchat_id: <code>{chat_id}</code>")
            return

        if cmd == "/env":
            sid = STATE.get("sandbox_id") or "(belum dibuat)"
            send(chat_id,
                 f"sandbox: <code>{html.escape(str(sid))}</code>\n"
                 f"template: <code>{html.escape(CFG['e2b_template'])}</code>\n"
                 f"model default: <code>{html.escape(CFG['default_model'])}</code>\n"
                 f"auto: <code>{CFG['auto']}</code>")
            return

        if cmd == "/shell":
            if not ENABLE_SHELL or user_id != OWNER:
                send(chat_id, "⛔ /shell nonaktif atau bukan owner.")
                return
            if not arg:
                send(chat_id, "Pakai: /shell &lt;command&gt;")
                return
            out = run_shell_sbx(arg)
            send(chat_id, f"<pre>{html.escape(out[:3800])}</pre>")
            return

        if cmd in ("/get", "/file", "/dl", "/send"):
            if not arg:
                send(chat_id, "Pakai: <code>/get &lt;path&gt;</code> "
                              "contoh <code>/get output.zip</code>")
                return
            path = arg if arg.startswith("/") else f"{SANDBOX_CWD}/{arg}"
            send_typing(chat_id)
            try:
                data = SBX.download(path)
            except Exception as e:
                send(chat_id, f"⚠️ Gagal baca <code>{html.escape(path)}</code>: "
                              f"{html.escape(str(e))}")
                return
            if not data:
                send(chat_id, f"⚠️ File kosong atau tidak ada: <code>{html.escape(path)}</code>")
                return
            if len(data) > CFG["max_send_mb"] * 1024 * 1024:
                send(chat_id, f"⚠️ File {len(data)/1048576:.1f} MB, batas kirim "
                              f"{CFG['max_send_mb']} MB.")
                return
            fname = os.path.basename(path) or "file.bin"
            ok = tg_send_document(chat_id, fname, data, caption=path)
            if not ok:
                send(chat_id, "⚠️ Gagal kirim dokumen ke Telegram.")
            return

        if cmd in ("/ls", "/dir"):
            path = arg if arg else UPLOAD_DIR
            if not path.startswith("/"):
                path = f"{SANDBOX_CWD}/{path}"
            out = run_shell_sbx(f"ls -la {shlex.quote(path)}")
            send(chat_id, f"<b>{html.escape(path)}</b>\n<pre>{html.escape(out[:3700])}</pre>")
            return

        send(chat_id, "Perintah tidak dikenal. Ketik /help.")
        return

    if att:
        handle_attachment(chat_id, msg, att)
        return

    send_typing(chat_id)
    t0 = time.time()
    reply = run_opencode(chat_id, text)
    log(f"[DONE] chat={chat_id} {time.time()-t0:.1f}s len={len(reply)}")
    send(chat_id, reply)


def worker(msg: dict):
    try:
        handle_message(msg)
    except Exception:
        log("[ERR] " + traceback.format_exc())


def poll_loop():
    offset = 0
    log(f"[+] IWXAGENT bot -> opencode@E2B. template={CFG['e2b_template']} "
        f"model={CFG['default_model']} auto={CFG['auto']}")
    while True:
        try:
            updates = tg_call("getUpdates", http_timeout=40, offset=offset,
                              timeout=30, allowed_updates=json.dumps(["message"]))
            if not updates:
                continue
            for up in updates:
                offset = up["update_id"] + 1
                msg = up.get("message")
                if msg:
                    fr = (msg.get("from") or {}).get("id")
                    log(f"[UPD] id={up['update_id']} from={fr} "
                        f"text={(msg.get('text') or '')[:60]!r}")
                    threading.Thread(target=worker, args=(msg,), daemon=True).start()
        except KeyboardInterrupt:
            log("[+] Berhenti.")
            break
        except Exception:
            log("[!] poll error: " + traceback.format_exc())
            time.sleep(3)


if __name__ == "__main__":
    poll_loop()
