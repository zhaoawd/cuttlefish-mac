# Contributing to cuttlefish-mac

Thanks for your interest in contributing! Bug reports, Apple Silicon (M1/M2/M3/M4) first-install reports, documentation improvements, and focused pull requests are all welcome.

## Development Setup

1. Clone the repository and use Python 3.12+:

```sh
git clone https://github.com/zhaoawd/cuttlefish-mac.git
cd cuttlefish-mac
```

2. Run the full offline unit test suite (no VM or Android image required):

```sh
python3 -B -m unittest discover -s tests -v
```

3. If you modify the Go shared gateway under `shared/`, run Go tests with the race detector:

```sh
cd shared && go test -race ./...
```

## Hardware / Integration Tests

When testing changes that affect QEMU boot, `prepare_phone.py`, macOS app windows, or `Cuttlefish.app`:

- Verify `python3 -B cfctl.py setup --check-only` (and `--json` output cleanliness — never print progress text to `stdout`).
- Test starting an instance (`cfctl.py --device my-phone device start --app-windows`), opening/closing a detached app window (`window open --detach com.android.settings`), running `doctor`, and graceful `device stop`.
- Never commit files under `.local-cf/` (all local builds, downloaded ZIPs, and VM disks stay gitignored).

## Pull Request Checklist

- Keep changes focused and minimal.
- Add or update unit tests in `tests/` for any bug fix or new CLI flag.
- Update `README.md` / `README.zh-CN.md` (or `docs/advanced.md`) if user-facing behavior or setup commands change.
- Ensure `python3 -B -m unittest discover -s tests -v` passes cleanly.
