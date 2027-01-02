# My Music Alexa Skill

Private Alexa skill (`de-DE`) that plays music from a self-hosted **Navidrome** server (Subsonic API) running on a Raspberry Pi or Linux server.

The skill acts purely as a controller: metadata queries run locally against Navidrome, and audio streams plus album cover art flow directly from Navidrome (via nginx HTTPS) to Echo devices.

## Features

- Play individual songs (with fuzzy fallback for pronunciation/transcription inaccuracies)
- Play shuffled queues by **genre** (live genres fetched from Navidrome, with generic German/English aliases + optional JSON file for custom library-specific aliases)
- Play shuffled queues by **artist / band** (both explicitly via *"spiele Musik von {artist}"* and automatically via *"spiele {artist}"*)
- Play all music randomly (*"spiele alles zufällig"*)
- Interactive **APL genre tile grid** on Echo Show (`4×2`) and Echo Spot (`2×2`) on launch, sorted by per-user play frequency with album cover art
- Suggest 3 random genres (*"welche Genres gibt es"*) & announce the currently playing track (*"wie heißt das Lied"*)
- Seamless auto-advancing queue (`AudioPlayer.PlaybackNearlyFinished`), plus Pause, Resume (with offset), Next, Previous, Stop
- Album cover art on Echo Show & Alexa app via `AudioItemMetadata.art`
- Navidrome `Now Playing` & scrobbling support
- Optional LAN-only live status & listening history page (`/status`)

## Repository Layout

```text
my-music-alexa/
├── .env.example                           # Required & optional environment variables template
├── docker-compose.yml                     # Optional Docker Compose stack (Navidrome + Skill)
├── alexa/
│   ├── skill.json.example                 # Alexa skill manifest template (copy to skill.json)
│   └── interactionModels/custom/
│       └── de-DE.json                     # German interaction model
├── skill/
│   ├── Dockerfile                         # Container image for the Flask/gunicorn skill
│   ├── app.py                             # Flask + ask-sdk-webservice-support endpoint (/alexa, /status, /static)
│   ├── apl.py                             # Echo Show / Echo Spot APL genre tile menu builder
│   ├── config.py                          # get_user_config() abstraction
│   ├── genre_stats.py                     # Persistent per-user genre play counts for APL sorting
│   ├── subsonic.py                        # Navidrome Subsonic API client
│   ├── queue_manager.py                   # Per-device in-memory playback queue
│   ├── genres.py                          # Genre alias & fuzzy matching (with JSON override support)
│   ├── status_page.py                     # LAN-only live status & history page
│   ├── static/                            # APL menu assets (bg.jpg, shuffle.png)
│   ├── requirements.txt
│   └── tests/test_skill.py                # Automated pytest suite
└── deploy/
    ├── genre-aliases.json.example         # Example custom genre alias mapping
    ├── navidrome.toml.example             # Navidrome server configuration template
    ├── navidrome.service                  # systemd unit for Navidrome
    ├── my-music-alexa.service             # systemd unit for the skill (gunicorn, 1 worker)
    ├── nginx-my-music-alexa.conf.example  # nginx location snippet (/alexa, /static, /status, /navidrome)
    └── deploy.sh                          # Syncs skill/ to your Pi and restarts the service
```

## Quick Start

### 1. Local Tests

```bash
cd skill
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest
.venv/bin/pytest -v
```

### 2. Alexa Skill Setup (`ask-cli` or Developer Console)

Copy `alexa/skill.json.example` to `alexa/skill.json`, set your public HTTPS domain (`https://music.example.com/alexa`) and desired skill display name.

> **Important:** Adjust `"invocationName"` in `alexa/interactionModels/custom/de-DE.json` (default: `"mein pi"`) to your preferred wake phrase before uploading. Avoid generic words like `"Musik"` or `"Radio"`, which Alexa often routes to Spotify, Amazon Music, or TuneIn instead of your custom skill.

Install and authenticate Amazon's `ask-cli` once (skip linking an AWS account by answering **`No`** — the skill runs on your own server, no AWS/Lambda needed):

```bash
ask configure

# 1. Create the skill once (returns your SKILL_ID: "amzn1.ask.skill....")
ask smapi create-skill-for-vendor --manifest file:alexa/skill.json

# 2. Upload and build the German interaction model
export SKILL_ID="amzn1.ask.skill.your-id-here"
ask smapi set-interaction-model -s "$SKILL_ID" -g development -l de-DE \
  --interaction-model file:alexa/interactionModels/custom/de-DE.json

# 3. Enable development testing on your own Echo devices
ask smapi set-skill-enablement -s "$SKILL_ID" -g development

# Later, whenever you change alexa/skill.json:
ask smapi update-skill-manifest -s "$SKILL_ID" -g development --manifest file:alexa/skill.json
```

Alternatively, paste `alexa/interactionModels/custom/de-DE.json` into the **Alexa Developer Console**, enable the **Audio Player** interface, set the HTTPS endpoint to `https://music.example.com/alexa` with a trusted CA certificate, and copy your `SKILL_ID` from the **Endpoint** page.

### 3. Server / Raspberry Pi Deployment

#### Option A: Docker Compose (Recommended for Pi 4/5, x86, NAS)

1. Copy `.env.example` to `.env` (`chmod 600`) and fill in `NAVIDROME_PUBLIC_URL`, `NAVIDROME_USER`, `NAVIDROME_PASSWORD`, `SKILL_ID` (plus optional `SKILL_DISPLAY_NAME` and `MUSIC_DIR=/path/to/your/music`).
2. Start Navidrome and the skill container:
   ```bash
   docker compose up -d --build
   ```
3. Configure nginx on the host using `deploy/nginx-my-music-alexa.conf.example` (both services bind to `127.0.0.1:4533` and `127.0.0.1:5050`), obtain a Let's Encrypt certificate (`sudo certbot --nginx -d music.example.com`), and create your dedicated non-admin Navidrome user (`alexa`) via the LAN Web UI.

#### Option B: Native systemd (Recommended for low-RAM 1 GB Raspberry Pi 3)

1. **Navidrome:** Copy `deploy/navidrome.toml.example` to `/var/lib/navidrome/navidrome.toml`, point `MusicFolder` to your library, enable `deploy/navidrome.service`, and create a dedicated **non-admin** Navidrome user (e.g. `alexa`) with a long random password.
2. **HTTPS & nginx:** Forward TCP port `443` (and `80` for Let's Encrypt) to your server, configure an nginx virtual host using `deploy/nginx-my-music-alexa.conf.example`, obtain a certificate via `sudo certbot --nginx -d music.example.com`, keep `error_log` at `warn`, test with `sudo nginx -t`, and reload nginx.
3. **One-time Python venv on the Pi** *(using system `python3-cryptography` avoids compiling Rust on 32-bit `armv7l` Raspberry Pi)*:
   ```bash
   sudo apt install -y python3-venv python3-cryptography
   sudo mkdir -p /opt/my-music-alexa/skill && sudo chown -R "$USER:$USER" /opt/my-music-alexa
   python3 -m venv --system-site-packages /opt/my-music-alexa/venv
   ```
4. **Configuration:** Create `/etc/my-music-alexa.env` (`chmod 600`) based on `.env.example`:
   - Set `NAVIDROME_INTERNAL_URL`, `NAVIDROME_PUBLIC_URL`, `NAVIDROME_USER`, `NAVIDROME_PASSWORD`, and `SKILL_ID`.
   - Optionally set `SKILL_DISPLAY_NAME` (spoken welcome message and `/status` dashboard title).
   - Optionally set `GENRE_ALIASES_FILE=/etc/my-music-alexa-genres.json` (see **Custom Genre Aliases** below).
5. **Deploy & start:** Install `deploy/my-music-alexa.service` into `/etc/systemd/system/` (adjust `User`/`Group`), enable it, and run from your workstation:
   ```bash
   PI_HOST=pi@raspberrypi.local ./deploy/deploy.sh
   ```

## Troubleshooting Notes

- **Echo announces the song/genre, then stays silent:** Check DNS for your public music domain (`dig A` and `dig AAAA`). If your DynDNS domain has an `AAAA` (IPv6) record pointing to your router instead of your server, devices on your LAN may hit your router's self-signed HTTPS certificate and silently abort playback. Use an IPv4-only DynDNS subdomain (or point `AAAA` directly to your server).
- **Alexa+ ("not supported on this device"):** Unpublished development AudioPlayer skills currently work most reliably with classic Alexa rather than Alexa+ preview runtimes.

## Custom Genre Aliases

By default, the skill fetches all available genres live from Navidrome (`getGenres`) and matches spoken requests using case-insensitive normalization, built-in German/English defaults (e.g. `80er` / `Achtziger` → `80's`, `Hip-Hop` → `Hip Hop`, `Drum and Bass` → `D'n'B`, `Neue Deutsche Welle` → `NDW`), and fuzzy matching.

If your library uses custom genre spellings or if German Alexa ASR mishears English genre names (for example hearing `"80 sind"` instead of `"80's Synth"`), you can define your own aliases in a JSON file without editing any Python code:

1. Copy `deploy/genre-aliases.json.example` to e.g. `/etc/my-music-alexa-genres.json`:
   ```json
   {
     "80 sind": "80's Synth",
     "synthiepop": "80's Synth",
     "klassik": "Classical",
     "filmmusik": "Soundtrack"
   }
   ```
   - **Key (left):** the phrase Alexa hears (case, hyphens, apostrophes, and umlauts are normalized automatically).
   - **Value (right):** the exact genre tag name stored in Navidrome. Entries whose target genre does not exist in Navidrome are safely ignored.
2. Point `GENRE_ALIASES_FILE=/etc/my-music-alexa-genres.json` in `/etc/my-music-alexa.env` and restart the service (`sudo systemctl restart my-music-alexa`).
3. **Finding misheard phrases:** Whenever Alexa cannot match a genre, the skill logs the exact recognized text. Watch the log while testing:
   ```bash
   sudo journalctl -u my-music-alexa -f
   ```
   Look for `Unmatched genre spoken='...'` and add that phrase as a key in your JSON file.

## Example Voice Commands (`de-DE`)

*(Assuming invocation name `mein pi` — replace with your chosen invocation name.)*

- *"Alexa, öffne mein pi"*
- *"Alexa, öffne mein pi und spiele Thunderstruck"*
- *"Alexa, öffne mein pi und spiele Rock"*
- *"Alexa, öffne mein pi und spiele Achtziger"*
- *"Alexa, öffne mein pi und spiele Queen"*
- *"Alexa, öffne mein pi und spiele alles zufällig"*
- *"Alexa, öffne mein pi und welche Genres gibt es"* (suggests 3 random genres)
- *"Alexa, öffne mein pi und welche Playlists gibt es"* (lists your Navidrome playlists)
- *"Alexa, öffne mein pi und spiele Playlist Party"* (or *"spiele Playlist Party zufällig"*)
- *"Alexa, öffne mein pi und wie heißt das Lied"* (announces the active track without interrupting playback)
- *"Alexa, Pause / Weiter / Nächstes / Vorheriges / Stop"*
