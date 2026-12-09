# Vendored source

- Package: `lark-channel-sdk`
- Version: `1.2.0`
- Source: `https://pypi.org/project/lark-channel-sdk/1.2.0/`
- Wheel: `lark_channel_sdk-1.2.0-py3-none-any.whl`
- Wheel SHA-256: `c08690572a099377cdeddc3a2a1402d9645879ad137e780d80060053dc8c1570`

The package is vendored under `src/lark_channel` so the Debian package can use
Ubuntu-distributed runtime dependencies without downloading Python packages at
install time. `core/utils/decryptor.py` contains a namespace fallback for
Ubuntu's `python3-pycryptodome`, which exposes `Cryptodome` rather than
upstream's default `Crypto` namespace.

Local WebSocket lifecycle patch (Vibe Monitor 0.20.1): each client uses an
owned asyncio.Runner instead of the upstream module-global loop. Message and
fragment-expiry tasks run on that loop; stop cancels only that client and
drains its tasks. This lets Codex replies and QuantServer approvals coexist.
