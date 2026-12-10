# IWXAGENT Bot — Telegram → opencode di E2B Sandbox

Bot Telegram yang menjembatani chat ke **opencode** yang jalan di **sandbox E2B**. Tidak butuh Termux, tidak butuh VPS. Proses bot ringan (cuma polling + panggil E2B), jadi cukup di bot-hosting.net.

Model yang dipakai: **Big Pickle** dan **DeepSeek V4.1 Flash Free** — dua-duanya gratis di opencode dan **tidak perlu API key LLM**. Satu-satunya key wajib: **E2B_API_KEY**.

## Struktur
```
bot.py            # bot Telegram + driver E2B
requirements.txt  # e2b, requests
.env.example      # contoh environment variable
.gitignore        # jangan commit .env / state.json
```

## Cara kerja
- Tiap pesan teks → `opencode run --format json -m <model> [--session <id>]` di dalam sandbox.
- **1 sandbox dipakai ulang** untuk semua chat. ID sandbox disimpan di `state.json`.
- Sandbox di-set `on_timeout=pause`, jadi saat idle dia pause (state + filesystem + sesi opencode tersimpan) dan **resume otomatis** saat pesan baru masuk.
- Tiap chat punya `sessionID` opencode sendiri → inget konteks per chat.
- Sandbox di-kill / hilang → otomatis dibuat baru dan sesi di-reset.
- **`AGENTS.md` (persona/memory) otomatis dipasang** ke `/home/user/AGENTS.md` di dalam sandbox saat pertama connect/create, lalu semua perintah opencode dijalankan dari `/home/user` supaya instruksi itu kepakai.
- **Terima file dari Telegram** (dokumen, foto, video, audio, voice, animasi, sticker): diunduh ke `/home/user/uploads/<chat_id>/<msg_id>_<nama>` di sandbox, lalu opencode yang proses. Caption dipakai sebagai instruksi.
- **Kirim file dari sandbox ke chat** lewat `/get <path>` (maks `MAX_SEND_MB`).`/ls <path>` untuk lihat isi folder.

## Deploy ke GitHub + bot-hosting.net

### 1. Push ke GitHub
```bash
cd ~/IWXAGENT
git init
git add bot.py requirements.txt .env.example .gitignore README.md AGENTS.md
git commit -m "telegram bot -> opencode on e2b"
git branch -M main
git remote add origin https://github.com/USERNAME/REPO.git
git push -u origin main
```
`.env` dan `state.json` sudah di-ignore — jangan pernah commit key.

### 2. Buat deployment di bot-hosting.net
1. Login → **New deployment** → pilih **Python**.
2. Sumber: **GitHub repository** kamu (boleh private).
3. **Start file/command**: `main.py` (default panel) atau `python main.py`
4. Tambah environment variables (menu Environment/Secrets):
   - `TG_BOT_TOKEN` = token dari @BotFather
   - `E2B_API_KEY` = key dari https://console.e2b.dev/?tab=keys
5. Deploy. Bot menulis log di console: `[+] IWXAGENT bot -> opencode@E2B`.

> Catatan: `requirements.txt` otomatis di-install (`e2b`, `requests`). Butuh Python 3.10+.

### 3. Kunci akses
1. Biarkan `TG_ALLOWED_IDS` kosong dulu, kirim `/id` ke bot di Telegram.
2. Catat `user_id` → isi `TG_ALLOWED_IDS` dan `TG_OWNER_ID` di env vars, redeploy.

## Environment variables
| Variabel | Wajib | Default | Keterangan |
|---|---|---|---|
| `TG_BOT_TOKEN` | ya | — | token @BotFather |
| `E2B_API_KEY` | ya | — | key E2B |
| `E2B_TEMPLATE` | tidak | `opencode` | template sandbox E2B |
| `E2B_TIMEOUT` | tidak | `900` | detik sandbox hidup sebelum pause |
| `CMD_TIMEOUT` | tidak | `180` | batas detik satu perintah opencode |
| `OC_MODEL` | tidak | `opencode/big-pickle` | model default |
| `OC_AUTO` | tidak | `true` | auto-approve tool di dalam sandbox |
| `MAX_RECV_MB` | tidak | `20` | batas file yang diterima dari Telegram |
| `MAX_SEND_MB` | tidak | `50` | batas file yang dikirim ke Telegram (`/get`) |
| `TG_ALLOWED_IDS` | tidak | kosong | whitelist user id (koma) |
| `TG_OWNER_ID` | tidak | `0` | user id owner (`/shell`) |
| `OC_ENABLE_SHELL` | tidak | `false` | buka `/shell` (owner) |

## Perintah bot
- `/start` `/help` — bantuan
- `/model` — lihat / ganti model
  - `/model bigpickle` → `opencode/big-pickle`
  - `/model deepseek` → `opencode/deepseek-v4.1-flash-free`
- `/get <path>` — kirim file dari sandbox ke chat (maks 50 MB)
- `/ls <path>` — lihat isi folder di sandbox
- `/reset` — sesi opencode baru untuk chat ini
- `/id` — user & chat ID
- `/env` — info sandbox & model
- `/shell <cmd>` — shell di sandbox (khusus owner + `OC_ENABLE_SHELL=true`)

## Catatan & batasan
- **Free model opencode** hanya jalan di dalam opencode (bukan API langsung) — karena kita menjalankan CLI opencode asli di sandbox, ini valid. Kalau muncul error `FreeTierError`/403 dari cloud IP, sambungkan provider sendiri (isi `OPENAI_API_KEY`/`ANTHROPIC_API_KEY`/key OpenRouter di env sandbox) lalu ganti `/model`.
- E2B Hobby: runtime kontinu maks 1 jam, tapi `pause` mereset jendela — aman karena sandbox pause saat idle.
- Sandbox pause disimpan default tanpa kedaluwarsa; tetap bisa di-`/shell` `opencode` dsb.
- Free model "gratis sementara", bisa berubah tanpa notice. Ganti model tinggal `/model`.
- Jangan taruh data rahasia di pesan — beberapa free model menyimpan data untuk perbaikan model.
