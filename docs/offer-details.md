# Offer details

Each model in a submission may add `capabilities.offer_details`:

- `categories`: `text`, `image`, `audio`, `video`, `retrieval`, `decision`.
- `features`: `chat`, `tool_calling`, `vision`, `reasoning`, `structured_output`,
  `image_generation`, `image_editing`, `speech_generation`, `transcription`,
  `realtime_audio`, `video_generation`, `video_understanding`, `embeddings`,
  `reranking`, `structured_decisions`, `streaming`, `prompt_caching`. These are declarations, not validator
  attestations.
- `token_rates`: `reasoning_input_per_m`, `reasoning_output_per_m`,
  `cache_write_5m_per_m`, `cache_write_1h_per_m`, `cache_read_per_m`.
- `video_rates`: one row per resolution (`480p`, `720p`, `1080p`, `1440p`, `2160p`).
  Each row has `billing_unit` (`million_tokens`, `second`, `video`),
  `without_reference` and `with_reference` as decimal strings or null. A request with a
  `reference_image` or `reference_video` is billed at `with_reference`.
- `media`: asynchronous media operations and rates; see [media models](media.md).

All rates are USD, 0–1000, with at most eight decimal places. Null means unsupported;
zero means free. Reasoning input and output rates go together. Video rows require the
`video` category; duplicate resolutions and empty rows are rejected, so use separate
480p and 720p rows even when they cost the same. Unknown fields are rejected.

Categories and features alone do not enable a protocol: list it in
`capabilities.protocols` too. Protocols: `chat`, `responses`, `messages`, `images`,
`image_edits`, `speech`, `transcriptions`, `translations`, `realtime`, `embeddings`,
`rerank`, `systemone`, `video` and `media`. The default is `chat` only.

## Retrieval

- `POST /v1/embeddings`: `model`, `input` (a string or up to 128 strings), optional
  `dimensions` (1–8192), `encoding_format` `float`.
- `POST /v1/rerank`: `model`, `query`, `documents` (up to 128 strings), optional `top_n`.

Both charge input tokens at the reviewed input price per million. Missing usage,
invalid dimensions, duplicate or out-of-range indices and wrong result counts fail
without charge. The miner forwards to the same upstream paths with its own key.

## Structured decisions (`systemone` protocol)

- `POST /v1/systemone`: `model`, `state` (a non-empty string, object or array) and
  `questions`: 1–64 named questions, each with `instructions` and a `type`: `noul`
  (optional `criteria` describing `true`/`false`), `choice` (`criteria` naming 1–255
  choices) or `score` (`criteria` listing 1–10 levels). Image `assets` and `box`
  questions are not supported yet. No streaming.

The reply must answer every question with its own type (a choice must be one of the
named choices) and report `usage.input_tokens`; otherwise it fails without charge.
Input tokens are charged at the input price per million, output tokens at the output
price (0 when the upstream does not charge output). Declare the `decision` category.

## Video (`video` protocol)

The gateway sends the miner a bounded synchronous `/v1/videos` request and owns the
buyer-facing asynchronous job. The miner returns inline MP4 bytes with the resolution,
duration and completion-token receipt.

The bundled miner supports upstreams with a create-task / poll-task video API. Set
`video_task_path` in your private `miner.json` to your upstream's task path. The
upstream must report a succeeded status, duration, resolution,
`usage.completion_tokens` and `content.video_url`. Other video APIs can be offered
through the [`media` protocol](media.md) with a recipe.

The miner downloads the HTTPS video URL without forwarding upstream credentials,
rejects private addresses and redirects, validates the MP4 and sends the bytes to the
gateway. Upstream URLs and task IDs never reach the buyer.

Token quotes reserve `max_completion_tokens` (default 2M) and charge actual completion
tokens; per-second quotes charge the validated duration; per-video quotes charge one
result. Wrong resolution or duration, missing usage, invalid media, a timeout or a
failed generation releases the buyer's reservation. The miner task deadline is
13 minutes.

## Image prices by size and quality

Image models can quote a price per image for each size and quality instead of one flat
`unit_prices.images`. Add `image_rates` to `offer_details` (category `image` required):

```json
"image_rates": [
  {"size": "1024x1024", "quality": "low",    "price": "0.004"},
  {"size": "1024x1024", "quality": "high",   "price": "0.020"},
  {"size": "1536x1024", "quality": "high",   "price": "0.030"}
]
```

Sizes are `1024x1024`, `1024x1536` and `1536x1024`; qualities are `low`, `medium` and `high`.
A request for a size or quality you do not list is not routed to this quote. A request that
omits size or quality, or asks for `auto`, is billed at your highest matching rate. Keep
`unit_prices.images` set to your lowest rate; it is shown as the "from" price.

## Transcription priced per minute

Transcription and translation quotes can charge per minute of input audio instead of per
request. Set `audio_per_minute` in `offer_details`; the gateway measures each upload and
bills per started second. Keep `unit_prices.transcriptions` equal to the same per-minute rate
for display.

```json
"audio_per_minute": "0.006"
```
