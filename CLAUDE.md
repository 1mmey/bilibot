# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is **bilibili-api** - a Python library for interacting with Bilibili's APIs. It provides async methods to access videos, live streams, users, comments, dynamic posts, and more. The library wraps 400+ Bilibili APIs and includes utilities for authentication, anti-spider measures, and data conversion.

**Important**: This is a crawler/API library. Only use for learning and testing. Malicious use violates the GPL-3.0 license.

## Development Setup

```bash
cd bilibili-api
pip3 install -r requirements.txt
python install.py  # CRITICAL: Initializes git hooks for linting and commit checks
```

**Required runtime dependency** (choose one):
```bash
pip3 install aiohttp      # Default choice
pip3 install httpx        # Alternative (no WebSocket)
pip3 install curl_cffi    # For TLS/JA3 fingerprint spoofing
```

## Running Tests

```bash
# Run all tests
python -m tests.main -a

# Tests require credentials via environment variables:
# BILI_SESSDATA, BILI_CSRF, BILI_BUVID3, BILI_DEDEUSERID
```

**Note**: Tests interact with real Bilibili APIs. Some require authentication. Set rate limit with `BILI_RATELIMIT` env var.

## Code Architecture

### Module Structure

- **`bilibili_api/{module}.py`**: Each API domain is a standalone module (video, user, live, bangumi, etc.)
- **`bilibili_api/utils/`**: Core utilities that power the library:
  - `network.py`: HTTP client abstraction, Credential class, request settings, anti-spider measures
  - `danmaku.py`: Danmaku (bullet comment) data structures
  - `sync.py`: Sync wrapper for async code
  - `aid_bvid_transformer.py`: Convert between AV/BV video IDs
- **`bilibili_api/clients/`**: HTTP client implementations (AioHTTPClient, HTTPXClient, CurlCFFIClient)
- **`bilibili_api/data/api/`**: JSON files defining all API endpoints with URLs, methods, parameters
- **`bilibili_api/exceptions/`**: Custom exceptions for various error conditions
- **`bilibili_api/tools/`**: Standalone tools (ivitools for interactive video, parser for URL parsing)

### Key Design Patterns

**API Definition System**: APIs are defined in JSON files under `data/api/`, loaded via `get_api()`. This separates API contracts from implementation logic.

**Multi-Client Support**: The library abstracts HTTP clients through `BiliAPIClient` interface. Priority: curl_cffi > aiohttp > httpx. Switch with:
```python
from bilibili_api import select_client
select_client("aiohttp")
```

**Credential Management**: Authentication uses the `Credential` class with `sessdata`, `bili_jct`, `buvid3`, `buvid4`, `dedeuserid`, `ac_time_value`. Most write operations require a Credential.

**Anti-Spider Measures**: 
- WBI signature calculation (`recalculate_wbi()`)
- Automatic buvid generation (`get_buvid()`)
- bili_ticket refresh mechanism
- All handled transparently by `utils/network.py`

**Async-First**: All API calls return coroutines. For sync execution, use `sync()` wrapper from `utils.sync`.

### Critical Files

- `bilibili_api/__init__.py`: Main exports, defines public API surface
- `bilibili_api/utils/network.py`: ~2000 lines, contains entire HTTP layer, Credential class, anti-spider logic
- `bilibili_api/video.py`: Reference implementation showing typical module structure

## Development Guidelines

**Code Style**: Google Python Style Guide + PEP8. Run Black for auto-formatting. Hooks enforce this.

**Commit Format**: Conventional Commits (enforced by git hooks):
```
feat: add new API
fix: correct parameter name
docs: update README
```

Breaking changes require `!` or `BREAKING CHANGE:` footer.

**Branching**: Work on feature branches from `dev`. PR to `dev`, never `main`.

**Documentation**: After adding APIs, run:
```bash
python3 scripts/doc_gen.py
```
This auto-generates documentation from docstrings.

**Python Version**: Code must run on Python 3.9+. Don't use features from 3.10+.

## Common Patterns

### Adding a New API Module

1. Create `bilibili_api/new_module.py`
2. Add API definitions to `bilibili_api/data/api/new_module.json`
3. Define classes/functions following existing patterns (see video.py)
4. Accept optional `credential: Credential` parameter for authenticated APIs
5. Use `Api(**api).update_params(**params).result` pattern
6. Add to `bilibili_api/__init__.py` exports
7. Create `tests/test_new_module.py`
8. Run `python3 scripts/doc_gen.py`

### Using Credentials

```python
from bilibili_api import Credential, video

credential = Credential(
    sessdata="your_sessdata",
    bili_jct="your_bili_jct", 
    buvid3="your_buvid3"
)

v = video.Video(bvid="BV1xx", credential=credential)
await v.like(True)  # Requires auth
```

### Handling Rate Limits

When you see `412 Precondition Failed`, IP is temporarily blocked. Use proxy:
```python
from bilibili_api import request_settings
request_settings.set_proxy("http://your-proxy.com")
```

## Testing Philosophy

Tests in `tests/` use real credentials and hit real APIs. They validate both API contracts and library behavior. Tests are named `test_{module}.py` and use async test functions.

**Important**: Tests may fail if Bilibili changes APIs. This is expected for a crawler library.
