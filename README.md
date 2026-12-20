# ExplainByAashu Studio

A zero-server YouTube studio for **@explainbyaashu**. You type one topic. A mobile-first web app on GitHub Pages starts a GitHub Actions job that writes a Hindi script, records the voiceover, generates an AI image for every scene, animates it with zoom/pan and moving text, burns captions, mixes music, renders an MP4 and publishes it to a GitHub Release together with ready-to-paste YouTube SEO text. You only upload the finished video yourself.

```
Phone (GitHub Pages app) --API--> GitHub Actions (render_video.yml)
                                        |
                                   orchestrator.py
                                        |
                           GitHub Release: output.mp4, captions.srt, seo.json, plan.json
```

## Files

| File | Purpose |
|---|---|
| `index.html` | The app: Create, Jobs, Library, Settings |
| `manifest.json` | Lets Android Chrome install it as an app |
| `tools.json` | Hugging Face Spaces, voices and fallbacks (edit here, not in Python) |
| `orchestrator.py` | The video builder (FFmpeg, Pillow, edge-tts, gradio_client) |
| `.github/workflows/render_video.yml` | Cloud renderer and Release publisher |

## 1. Push the repo to GitHub

1. On GitHub, create a **public** repository named `explainbyaashu-studio` (GitHub Pages is free for public repos). Leave it empty: no README, no license.
2. Put these files in the repo root, keeping the `.github/workflows/` folder exactly as is.
3. From a terminal (for example Termux):

```bash
cd explainbyaashu-studio
git init
git add .
git commit -m "ExplainByAashu Studio"
git branch -M main
git remote add origin https://github.com/YOUR-USERNAME/explainbyaashu-studio.git
git push -u origin main
```

Use your GitHub username in the URL. When asked for a password, paste a personal access token (a classic token with `repo` scope works for pushing; the app token below is different).

## 2. Turn on GitHub Pages

1. Open the repo, then **Settings → Pages**.
2. Under **Build and deployment**, set **Source** to *Deploy from a branch*.
3. Choose branch **main** and folder **/ (root)**, then **Save**.
4. After a minute your app is live at `https://YOUR-USERNAME.github.io/explainbyaashu-studio/`.
5. Open that link in Chrome on your phone, then menu → **Add to Home screen** (or **Install app**).

## 3. Allow Actions to publish Releases

Open **Settings → Actions → General → Workflow permissions**. The workflow already requests `contents: write`, but if your account or organization restricts it, choose **Read and write permissions** here and save.

## 4. Create the Fine-Grained Personal Access Token

The web app uses this token to start jobs and read results.

1. Go to <https://github.com/settings/personal-access-tokens/new>.
2. **Token name**: `explainbyaashu-studio`. **Expiration**: pick what you like (90 days or more).
3. **Repository access**: *Only select repositories*, then choose `explainbyaashu-studio`.
4. **Repository permissions**:
   - **Contents: Read and write**
   - **Actions: Read and write**
   - (Metadata: Read is added automatically.)
5. Click **Generate token** and copy it (it starts with `github_pat_`). GitHub shows it only once.
6. In the app, open **Settings**, enter your username, repo name, branch (`main`) and the token, then tap **Save settings**.
7. Tap **Export JSON backup** and keep the file somewhere private, so you can restore settings on a new phone.

## 5. Add the Gemini key (strongly recommended)

Without it the script comes from a plain template. With it, Google Gemini writes a real Hindi script with a hook, examples and a visual idea for every scene.

1. Open <https://aistudio.google.com>, sign in with Google and choose **Get API key** (free).
2. In your GitHub repo: **Settings → Secrets and variables → Actions → New repository secret**.
3. Name it exactly `GEMINI_API_KEY` and paste the key.

## 6. Optional: Hugging Face token (`HF_TOKEN`)

Used as a backup script writer and backup image generator (FLUX), and it raises limits for the experimental B-roll toggle.

1. Create a **read** token at <https://huggingface.co/settings/tokens>.
2. Add it as a repository secret named exactly `HF_TOKEN`.

Everything still renders without either key: the script falls back to a template and visuals fall back to styled slides.

## Using the app

1. **Create**: type a topic, pick 9:16 (Shorts) or 16:9, choose 3 to 5 points and the toggles, then tap **Generate Video in Cloud**. Leave *AI image for every scene* on for the best look.
2. **Jobs**: watch the run go from queued to in progress to completed. A link opens the live logs on GitHub.
3. **Library**: play the video, tap **Download MP4**, and copy the title, description and hashtags into YouTube.

## What each stage does

1. **Plan**: scenes are an intro hook, your main points, then an outro asking viewers to subscribe to @explainbyaashu. Gemini writes the Hindi narration and an image idea per scene. Backup order: a Hugging Face model, then a built-in template.
2. **Voice**: `edge-tts` with `hi-IN-MadhurNeural` (backup voice `hi-IN-SwaraNeural`). `ffprobe` measures each clip so scenes last exactly as long as the speech plus a short pause.
3. **Visuals**: each scene gets an AI image (free Pollinations service first, Hugging Face FLUX as backup). The image is darkened, then animated with one of four camera moves (push in, pull out, pan left, pan right). The title and key line slide up and fade in on a glass panel with the @explainbyaashu watermark. If images fail twice in a row, the remaining scenes use styled animated slides, so the job still finishes. The optional *Hugging Face B-roll* toggle tries real moving clips from `Lightricks/ltx-video-distilled` instead, but free Spaces are often busy.
4. **Captions**: `captions.srt` is timed from the real audio length of each scene. Burned captions are white with a dark outline.
5. **Mix and render**: fades between scenes, optional background pad at -20 dB, `loudnorm`, H.264 + AAC 192k at 30 fps, 1080x1920 or 1920x1080.
6. **SEO**: `seo.json` holds the title, a two-line description with @explainbyaashu, and 10 hashtags. They are also embedded in the Release notes so the app can show them.

If burning captions or mixing music ever fails, the renderer retries without them, so you still get an MP4.

## Customising

- **Voice, image style, models or Spaces**: edit `tools.json` (`image_gen.style_suffix` sets the look of every image). If a Hugging Face Space changes its API, check it with
  `python -c "from gradio_client import Client; Client('SPACE-ID').view_api()"` and update `api_name` and `params`.
- **Not wired yet**: `tts_primary` (F5-TTS needs a reference voice sample), `whisper_primary` and `bgm_primary` (MusicGen) are listed in `tools.json` but disabled. Voice is always `edge-tts`, captions use scene timing, and music is an FFmpeg-generated ambient pad.
- **Run locally** (needs ffmpeg, fonts-noto-core, `pip install edge-tts pillow gradio_client`):

```bash
python3 orchestrator.py --topic "UPI kaise kaam karta hai" --format 9:16 --points 3 \
  --use-hf false --burn-captions true --add-bgm true --output-dir dist
```

## Troubleshooting

| Message in the app | Fix |
|---|---|
| Token rejected (401) | Create a new token and save it in Settings |
| Missing permissions (403) | Token needs Contents and Actions: Read and write on this repo |
| Not found (404) | Check username and repo name; confirm `.github/workflows/render_video.yml` is on `main` |
| Could not start the workflow (422) | Branch name in Settings must match the branch holding the workflow |
| Images look like plain slides | The free image service was busy or blocked. Re-run the job and check the AI image lines in the logs |
| Script feels generic | The `GEMINI_API_KEY` secret is missing or wrong |
| Hindi text shows as boxes | The workflow installs `fonts-noto-core`; check the "Install system packages" step in the logs |
| Video will not play in Library | Use **Download MP4**; some phones block streaming from release storage |

Videos are stored as GitHub Release assets (up to 2 GB each). Delete old releases from the repo's **Releases** page to free space.
