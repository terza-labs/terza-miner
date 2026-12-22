# Changelog

## 0.2.0 - 2026-12-22

### Added
- Quote one model at several prices: each group has its own price, tier and upstream key.
- Music generation and covers, plus media recipes with preparation steps, input links,
  fallbacks and optional list items.
- More upstream video formats: `xai`, `kling` and `openai`, next to `ark`.
- `image_api: "chat"` for upstreams that return images inside a chat completion.
- `no_streaming` for models whose upstream cannot stream.
- Image prices by size and quality, transcription priced per minute, and structured
  decisions.
- Optional uptime reporting from your upstream's status feed.
- MIT license.

### Changed
- Long answers keep streaming for up to two hours; a request ends only after 180 seconds
  without data. Before, it was cut off after 180 seconds in total.
- Buyers are told when a video request was refused for its content or its settings.
- The release binary contains only the miner service and is about 40% smaller.

### Upgrading
Install the new CLI and binary, then restart `terza-miner serve`. Existing configuration
and quotes keep working.
