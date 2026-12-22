# Media models

Terza Inference supports asynchronous media generation (video, images, music, sound)
from any miner, without provider-specific code. Three rules hold throughout:

1. **One neutral contract.** Buyers and the gateway speak only this protocol. No
   upstream vendor's names, endpoints or field names appear in gateway code.
2. **Translation is the miner's job.** A miner maps this protocol to its own upstream,
   either with the bundled miner's declarative recipes (section 5) or with its own
   implementation of the miner endpoints (section 4).
3. **The gateway bills what it measures.** Output type, count, duration and
   resolution are measured by the gateway from the delivered files; miner claims are
   never billed directly.

## 1. Operations

A closed, versioned list. A model declares the subset it supports (section 3).

| Operation | Required inputs | Optional inputs | Output |
| --- | --- | --- | --- |
| `text_to_video` | — | — | video |
| `image_to_video` | `first_frame` ×1 | — | video |
| `frames_to_video` | `first_frame` ×1, `last_frame` ×1 | — | video |
| `reference_to_video` | `reference_image` ×1+ or `reference_video` ×1 | both | video |
| `video_extend` | `source_video` ×1 | — | video |
| `video_edit` | `source_video` ×1 | `reference_image`, `mask` | video |
| `lip_sync` | `source_video` ×1, and `audio` ×1 or `prompt` as the spoken script | — | video |
| `text_to_image` | — | `reference_image` | image |
| `image_edit` | `source_image` ×1+ | `mask` ×1 | image |
| `text_to_music` | `prompt` and/or `params.lyrics` | — | audio |
| `music_cover` | `source_audio` ×1 | `prompt`, `params.lyrics`, `params.style` | audio |
| `sound_effect` | `prompt` | `source_video` ×1 | audio |

Adding an operation is a protocol version change, never a per-vendor special case.

## 2. Buyer API

All requests use the buyer API key (`Authorization: Bearer`). The miner, its upstream,
upstream task IDs and upstream download URLs are never returned.

### Create

`POST /v1/media/tasks`

```json
{
  "model": "example-video-model",
  "operation": "image_to_video",
  "prompt": "A paper boat drifting down a rainy street",
  "negative_prompt": "blurry",
  "inputs": [
    {"role": "first_frame", "media": "data:image/png;base64,iVBOR..."},
    {"role": "reference_image", "task_output": "tzmt_01H...#0"}
  ],
  "params": {"duration_seconds": 5, "resolution": "1080p", "aspect_ratio": "16:9",
             "count": 1, "seed": 42, "audio": true},
  "options": {"camera_motion": "slow_pan"}
}
```

- `inputs[].media` is an inline `data:` URI (images ≤ 24 MiB, video/audio ≤ 64 MiB
  each, ≤ 96 MiB per request). `inputs[].task_output` references output *n* of an
  earlier task owned by the same tenant and still stored. External URLs are rejected.
- `params` is a closed, typed set: `duration_seconds` (number), `resolution`
  (`480p`…`2160p`), `aspect_ratio` (`W:H`), `count` (1–4), `seed` (integer), `audio`
  (bool), `lyrics` (string ≤ 3,000), `instrumental` (bool), `style` (string ≤ 200).
- `options` carries model-specific settings. Only names and values the offer declares
  (section 3) are accepted; anything else is rejected before charging.
- Every value is validated against the selected offer's declaration before the
  reservation. The reservation is the maximum possible charge (section 3.2).

Response `202`: the task object with `status: "queued"`.

### Read and download

- `GET /v1/media/tasks/{id}` → the task object.
- `GET /v1/media/tasks/{id}/outputs/{n}` → the file, `Content-Type` as measured.
- Outputs are stored encrypted and expire 24 hours after completion
  (`status: "expired"`). Reads and downloads never charge again.

```json
{
  "id": "tzmt_01H...", "object": "media.task", "model": "example-video-model",
  "operation": "image_to_video", "status": "succeeded", "progress": 100,
  "created_at": 1792400000, "completed_at": 1792400096, "expires_at": 1792486496,
  "outputs": [{"index": 0, "type": "video", "mime": "video/mp4",
               "duration_seconds": 5.04, "width": 1920, "height": 1080, "has_audio": true}],
  "usage": {"unit": "second", "billed_units": 5, "amount_usd": "0.60000000"},
  "error": null
}
```

`status`: `queued` → `running` → `succeeded` | `failed` | `expired`. A failed task
releases the whole reservation; `error.code` is one of `miner_failed`,
`nonconforming_output`, `timeout`, `rejected_input`, `content_refused`.

## 3. Offer declaration

Each media model in a miner submission declares what it accepts and what it costs,
inside `capabilities.offer_details.media`. Review approves this declaration like any
quote; changing it requires re-review.

```json
"media": {
  "operations": {
    "image_to_video": {
      "inputs": {"first_frame": {"min": 1, "max": 1}},
      "params": {"duration_seconds": {"allowed": [5, 10]},
                 "resolution": {"allowed": ["720p", "1080p"]},
                 "aspect_ratio": {"allowed": ["16:9", "9:16", "1:1"]},
                 "count": {"max": 1}, "audio": {"allowed": [true, false]}},
      "options": {"camera_motion": {"type": "enum", "values": ["static", "slow_pan", "zoom_in"]}},
      "output": "video",
      "max_wait_seconds": 900
    }
  },
  "rates": [
    {"operation": "image_to_video", "when": {"resolution": "1080p", "audio": true}, "unit": "second", "usd": "0.12"},
    {"operation": "image_to_video", "when": {"resolution": "1080p"}, "unit": "second", "usd": "0.10"},
    {"operation": "image_to_video", "unit": "second", "usd": "0.06"}
  ]
}
```

### 3.1 Units

| Unit | Charged per | Measured as |
| --- | --- | --- |
| `task` | completed task | one per succeeded task |
| `output` | delivered output file | conforming outputs |
| `second` | second of output media | measured duration, rounded up to 0.1 s, capped at the requested duration |

The first `rates` entry whose `operation` and every `when` value match the request
applies (most specific first). A request no rate matches is rejected before charging.

### 3.2 Reservation and settlement

- Reserve = matched rate × maximum units (`count` × requested duration for `second`).
- Settle = matched rate × measured units of **conforming** outputs, never above the
  reservation. Non-conforming results fail the task and release everything.

### 3.3 Conformance (the media receipt check)

The gateway downloads every output and measures it (sandboxed media prober with
time and size limits). An output conforms when all hold:

- its real container/codec matches the operation's output type (decodable);
- output count equals the requested `count`;
- video/audio duration ≥ 90% of the requested duration;
- video/image resolution is at least the requested tier (short side ≥ 480/720/1080/1440/2160);
- `audio: true` was requested ⇒ a video has an audio stream.

Any failure → `nonconforming_output`, no charge, miner health failure, and the reason
plus measurements are recorded privately (as for rejected token receipts).

## 4. Gateway ↔ miner protocol

Every call is a signed gateway request (Ed25519); the miner rejects
anything else. The miner's IDs and URLs stay between gateway and miner.

| Call | Purpose |
| --- | --- |
| `POST /v1/media/tasks` | Body = the buyer request after validation, all inputs inline. Must return `202 {"id": "<miner task id>"}` within 30 s. |
| `GET /v1/media/tasks/{id}` | `{"status": "queued\|running\|succeeded\|failed", "progress": 0-100?, "outputs": [{"index": 0}], "error": {"code"}?}` |
| `GET /v1/media/tasks/{id}/outputs/{n}` | The file bytes. Must stay available ≥ 1 hour after success. |

The gateway polls every 5 s (backing off to 30 s), up to the operation's declared
`max_wait_seconds` (≤ 1,800). Restarts resume polling from stored state; tasks that
cannot be resumed fail and release.

## 5. Bundled miner: declarative recipes

The bundled miner implements section 4 for any upstream that follows the common
**submit → task id → poll → result URLs** pattern, configured per model and operation
in the miner's private config. No vendor names are compiled in.

```json
"media_recipes": {
  "image_to_video": {
    "submit": {"method": "POST", "path": "/upstream/path/for/i2v",
               "body": {"model": "{{upstream_model}}", "prompt": "{{prompt}}",
                        "image": "{{inputs.first_frame.base64}}",
                        "duration": "{{params.duration_seconds|string}}",
                        "resolution": "{{params.resolution}}", "camera": "{{options.camera_motion}}"}},
    "task_id": "$.data.task_id",
    "poll": {"method": "GET", "path": "/upstream/path/for/i2v/{{task_id}}"},
    "status": {"path": "$.data.status", "running": ["submitted", "processing"],
               "succeeded": ["succeed"], "failed": ["failed"]},
    "outputs": "$.data.result.videos[*].url",
    "error": "$.data.message"
  }
}
```

- Templates: `{{field}}` with filters `string`, `int`, `base64`, `data_uri`; a field
  absent from the request removes its key from the body.
- Paths: a small JSONPath subset (`$.a.b`, `[n]`, `[*]`).
- Output URLs are fetched by the miner (public HTTPS only, size-capped) and served to
  the gateway from the miner; they are never forwarded.
- Upstreams that need inputs as URLs: declare `"input_urls": true` on the operation. The
  gateway then also sends each input as `inputs[].url`, an unguessable HTTPS link that
  expires 10 minutes after `max_wait_seconds`. Templates read it as
  `{{inputs.<role>.url}}` (`all_url` for several).
- Multi-step upstreams: `prepare` lists up to 4 steps run before `submit`. Each step has
  its own `submit`, optional `task_id`/`poll`/`status`, and `save` (name → JSONPath in the
  step's final response; every path must match). Saved names are template variables for
  later steps and the main call.
- Fallbacks: `{{a ?? b}}` takes the first present value. A quoted alternative is a
  literal: `{{prompt ?? 'Animate this image'}}`.
- Paths may index lists: `{{inputs.reference_image.all_url.1}}`. An object inside a body
  list is kept only when every field it references is present, so a recipe can list
  optional items and send only the ones the buyer provided.
- Follow-up actions on an earlier result (upscale, extend) are out of scope for recipes;
  such miners implement section 4 directly.

## Limits of the bundled miner

- Task state is kept in memory: restarting the miner loses running tasks, and the
  gateway fails them as `miner_failed` and releases the buyer's reservation.
- A task whose offer is withdrawn mid-run (paused, exited or deregistered) fails and
  releases (`offer_withdrawn`).
- Recipes also support a custom auth header, synchronous results (no `task_id` or
  `poll`), base64 outputs (`outputs_encoding`) and a `progress` path. Template filters:
  `string`, `int`, `float`, `bool`; input fields `base64`, `data_uri`, `mime`, `count`,
  `all_base64`, `all_data_uri`.

## Scoring

Media models earn emissions when they are available and conforming: gateway health
checks, the share of conforming outputs among real tasks, and a few validator probes
per day using the cheapest declared parameters. Below 90% conformance the score is 0.
Output quality is not graded yet.
