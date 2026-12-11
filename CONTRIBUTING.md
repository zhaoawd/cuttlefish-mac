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
go -C shared vet ./...
go -C shared test -race -count=1 ./...
```

The [host CI workflow](.github/workflows/tests.yml) runs Python 3.12 tests and the wheel installation check on both macOS 15 and Ubuntu 24.04. It compiles six native helpers on macOS. The Go job runs vet and race tests on Ubuntu, builds all packages for Linux/arm64, and builds `cmd/lan-relay` for Darwin/arm64. When recording local results, include the host OS, interpreter, skip count and build targets. Record hardware and browser acceptance separately.

## Hardware / Integration Tests

When testing changes that affect QEMU boot, `prepare_phone.py`, macOS app windows, or `Cuttlefish.app`:

- Verify `python3 -B cfctl.py setup --check-only` (and `--json` output cleanliness — never print progress text to `stdout`).
- Test starting an instance (`cfctl.py --device my-phone device start --app-windows`), opening/closing a detached app window (`window open --detach com.android.settings`), running `doctor`, and graceful `device stop`.
- Never commit files under `.local-cf/` (all local builds, downloaded ZIPs, and VM disks stay gitignored).

The offline Lima tests exercise the three shell entrypoints and inject guest lifecycle failures using command substitutes. To test loss of an actual SSH connection, start the dedicated `cf-qa` Lima guest with the QA volume unmounted, both CVDs stopped, the ADB listener closed, and the gateway service and node timer inactive. The test starts one CVD, removes its host-side staging directory, terminates its SSH client, and checks the guest again over a separate connection.

```sh
CF_TEST_LIMA_DISCONNECT=1 python3 -B -m unittest discover -s tests -p test_lima_acceptance.py -k test_ssh_client_loss_restores_idle_guest -v
```

## Pull Request Checklist

- Keep changes focused and minimal.
- Add or update unit tests in `tests/` for any bug fix or new CLI flag.
- Update `README.md` / `README.zh-CN.md` (or `docs/advanced.md`) if user-facing behavior or setup commands change.
- Ensure `python3 -B -m unittest discover -s tests -v` passes cleanly.
