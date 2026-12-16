# Model Reference

Adapt AI does not bundle or redistribute any model weights. It recommends a
model based on your hardware, and Ollama downloads it directly from the
model's own source the first time you use it. The license for each model you
choose to pull is between you and its publisher.

**Catalog last reviewed: December 2026.** The catalog (`AVAILABLE_MODELS`)
and the VRAM bands (`VRAM_RECOMMENDATION_BANDS`) live in `app.py`. See
[Keeping the catalog current](#keeping-the-catalog-current) below.

## Model licenses

| Model tag | Publisher | License |
|-----------|-----------|---------|
| `qwen3:0.6b` | Alibaba | [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) |
| `qwen3:1.7b` | Alibaba | [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) |
| `qwen3:4b` | Alibaba | [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) |
| `qwen3:8b` | Alibaba | [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) |
| `qwen3:14b` | Alibaba | [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) |
| `qwen3:30b` | Alibaba | [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) |
| `qwen2.5vl:7b` | Alibaba | [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) |
| `gemma3:1b` | Google | [Gemma Terms of Use](https://ai.google.dev/gemma/terms) |
| `gemma3:4b` | Google | [Gemma Terms of Use](https://ai.google.dev/gemma/terms) |
| `gemma3:12b` | Google | [Gemma Terms of Use](https://ai.google.dev/gemma/terms) |
| `gemma3:27b` | Google | [Gemma Terms of Use](https://ai.google.dev/gemma/terms) |
| `phi4-mini` | Microsoft | [MIT](https://opensource.org/license/mit/) |
| `phi4` | Microsoft | [MIT](https://opensource.org/license/mit/) |
| `llama3.2:3b` | Meta | [Llama 3.2 Community License](https://www.llama.com/llama3_2/license/) |
| `llama3.2-vision` | Meta | [Llama 3.2 Community License](https://www.llama.com/llama3_2/license/) |

The Llama Community Licenses require attribution ("Built with Llama") if you
redistribute the models or a system built on their outputs — see the linked
license text for the exact terms before deploying beyond a local demo. Gemma
is also subject to Google's Gemma terms, so check those terms before using it
in a redistributed product.

## Model catalog

These are the model tags exposed in the app. **Size** is the default (Q4)
download size reported by the Ollama registry (reproduce with
`python tools/check_model_tags.py --sizes`). **Needs** is the app's `min_gb`:
weights plus a working KV cache, roughly size + 1–2 GB.

| Model tag | Size | Needs | Notes |
|-----------|------|-------|-------|
| `qwen3:0.6b` | 0.52 GB | 1.0 GB | Smallest general-purpose option |
| `gemma3:1b` | 0.81 GB | 1.5 GB | Compact Gemma 3 text model, 32K context |
| `qwen3:1.7b` | 1.36 GB | 2.5 GB | Lightweight chat model with strong reasoning for its size |
| `llama3.2:3b` | 2.02 GB | 3.0 GB | Fast Llama 3.2 text model (no thinking mode) |
| `phi4-mini` | 2.49 GB | 3.5 GB | Microsoft Phi-4 Mini (3.8B), good at maths and code, 128K context |
| `qwen3:4b` | 2.50 GB | 3.5 GB | Best text model in the ~4B class |
| `gemma3:4b` | 3.35 GB | 4.5 GB | Multimodal Gemma 3 model for image understanding |
| `qwen3:8b` | 5.23 GB | 6.5 GB | Strong 8B general-purpose model |
| `qwen2.5vl:7b` | 5.97 GB | 7.5 GB | Vision-language model, good at documents, charts and OCR |
| `llama3.2-vision` | 7.82 GB | 9.5 GB | Llama 3.2 Vision (11B) image reasoning model |
| `gemma3:12b` | 8.16 GB | 10.0 GB | Multimodal Gemma 3 model for 10–12 GB GPUs |
| `phi4` | 9.05 GB | 11.0 GB | Microsoft Phi-4 (14B), reasoning-focused |
| `qwen3:14b` | 9.28 GB | 11.5 GB | Strongest model that fits a 12–16 GB GPU |
| `gemma3:27b` | 17.41 GB | 20.0 GB | Gemma 3 flagship, multimodal |
| `qwen3:30b` | 18.56 GB | 21.0 GB | Mixture-of-experts (30B total, 3B active): large-model quality at small-model speed |

## VRAM recommendation bands

`recommend_model_for_vram` returns one model per tier: the strongest catalog
model whose **Needs** fits inside the band's lower bound, so the pick works
at every point in the band. (Without an NVIDIA GPU, the app uses half of
system RAM as the budget.)

| VRAM band | Pick | Was | Why |
|-----------|------|-----|-----|
| < 1.5 GB | `qwen3:0.6b` | `qwen2.5:0.5b` | Same size class (0.52 vs 0.40 GB); Qwen 3 is the newer generation and clearly better at instruction following and reasoning. Also the fallback for any machine below every band. |
| 1.5–2.5 GB | `gemma3:1b` | `qwen2.5:1.5b` | Smallest option that's a real step up from 0.6B while leaving room for the KV cache in 1.5 GB; `qwen3:1.7b` (1.36 GB of weights) is too tight here. |
| 2.5–3.5 GB | `qwen3:1.7b` | `llama3.2:1b` | The old pick was *smaller* than the 1.5–2.5 GB pick, a regression. Qwen 3 1.7B clearly beats Llama 3.2 1B, is roughly on par with Llama 3.2 3B at two-thirds the size, and fits with headroom. |
| 3.5–4.5 GB | `qwen3:4b` | `phi3:mini` | Same 2.5 GB footprint as `phi4-mini`, and stronger on general chat and reasoning; Phi-3 Mini is two generations old. `phi4-mini` stays in the catalog for maths/code and long-context use. |
| 4.5–6.5 GB | `gemma3:4b` | `llama3.2:3b` / `mistral:7b` | Comparable text quality to `qwen3:4b`, plus image understanding, which this app supports through attachments. The old 5.5–7.5 band recommended `mistral:7b` (needs ~8 GB) on 5.5 GB cards, which didn't fit. |
| 6.5–10 GB | `qwen3:8b` | `mistral:7b` / `llama3.1:8b` | Qwen 3 8B is the strongest model in the 7–8B class on Ollama and fits 8 GB GPUs (5.23 GB of weights). |
| 10–12 GB | `gemma3:12b` | `gemma2:9b` | Larger and newer than Gemma 2 9B, with vision and a 128K context, and fits a 10 GB card. |
| 12–20 GB | `qwen3:14b` | `gemma2:9b` | Previously 12 GB+ got the same 9B model as 10 GB; Qwen 3 14B is a full size class up and fits 12 GB cards. |
| 20–24 GB | `gemma3:27b` | `gemma2:9b` | New tier: Gemma 3's flagship fits 20–24 GB cards (e.g. RTX 3090/4090 with other apps open). |
| ≥ 24 GB | `qwen3:30b` | `gemma2:9b` | New tier: MoE model with only 3B parameters active per token, so it's competitive with 27–32B dense models (stronger on reasoning and code) while generating much faster. |

### Notes on newer-generation models

- **Llama 3.3** is only published as a 70B model (`llama3.3`, ~42.5 GB), so
  it's above every consumer tier this app targets and isn't in the catalog.
  Llama 3.2 3B and 3.2 Vision remain as Meta's options in the right size
  classes.
- **Phi-4** (`phi4`, 14B) and **Phi-4 Mini** (`phi4-mini`, 3.8B) are in the
  catalog as alternatives but aren't band picks: Qwen 3 matches or beats them
  at the same footprint for general chat.
- **Qwen 3 thinking mode:** Qwen 3 models can emit a reasoning trace before
  answering. The chat endpoint turns thinking off (`think=False`) for any
  model whose `ollama show` capabilities include `thinking`, so replies stream
  straight away and no `<think>` tags reach the chat UI.

### Retired from the catalog

Superseded by the picks above and removed in the December 2026 refresh (the
tags still resolve on Ollama, so chats that used them keep working if the
model is already pulled): `qwen2.5:0.5b`, `qwen2.5:1.5b`, `gemma2:2b`,
`gemma2:9b`, `phi3:mini`, `llama3.2:1b`, `mistral:7b`, `llama3.1:8b`,
`llava:7b`, `llava:13b` (replaced by `gemma3:4b`/`qwen2.5vl:7b`/`gemma3:12b`
for vision).

## Keeping the catalog current

Ollama's library changes: new generations land and old tags occasionally get
renamed or retired. To keep recommendations from going stale:

1. **Tag check (automated):** `python tools/check_model_tags.py` asks the
   Ollama registry for every catalog tag and fails if one no longer resolves.
   It also checks that every band points at a catalog model, that the bands
   are contiguous, and that each band's model fits its lower bound. It needs
   only the Python standard library (no Ollama install), and
   `.github/workflows/check-model-tags.yml` runs it weekly and on any change
   to `app.py`.
2. **Periodic review (manual):** when a new model family lands on Ollama (or
   at least every few months), re-evaluate each band against same-size-class
   models, update `AVAILABLE_MODELS` / `VRAM_RECOMMENDATION_BANDS`, and update
   the tables and reasoning on this page plus the "last reviewed" date here
   and in `app.py`.
