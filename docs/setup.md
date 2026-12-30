# Detailed Setup Guide

## Prerequisites

- **Python 3.10+**
- **A Betfair account** with the Exchange API activated and an **app key** registered ([Betfair Developer Program](https://developer.betfair.com/))
- *(Optional)* **Azure SQL database** if you want to publish market-level results
- *(Optional, for Azure)* **ODBC Driver 18 for SQL Server** installed on the machine running the publish step
- *(Optional, for scheduled mode)* **Two-factor authentication enabled** on your Betfair account — required to enroll the client certificate used by non-interactive login

## Install

```bash
git clone https://github.com/gazuty/betfair-results-downloader.git
cd betfair-results-downloader
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

Editable install (`-e`) is recommended so you can pull updates without reinstalling.

`pip install -e .` takes the newest release of each dependency. To install the exact versions the scheduled job is run with instead, use the lock. The lock describes one environment, the one the scheduled job runs in: it was resolved on Python 3.14 on macOS and is checked in CI on Python 3.14 on Linux. It needs Python 3.12 or newer (its numpy pin does not support older versions) and has not been resolved or checked on Windows. Anywhere else, use `pip install -e .` above.

```bash
pip install --no-deps -r requirements.lock.txt
pip install --no-deps -e .
pip check
```

`--no-deps` stops pip resolving anything the lock does not name, and `pip check` reports a package the lock is missing.

## Credentials file

The app reads credentials from `secrets/credentials.json` by default. You can store the real file anywhere (recommended: a local, non-cloud-synced directory such as `~/.betfair/`, mode 600 — cloud sync clients can evict the file to an online-only placeholder, which breaks non-interactive login, and their version history retains old copies of your secrets) and point at it via a tiny pointer file.

**To store `credentials.json` outside the repo:**

Create `secrets/credentials.location.json` (git-ignored by default) with:

```json
{"path": "/absolute/path/to/your/credentials.json"}
```

The resolver handles `~` expansion and relative paths. See [`secrets.py`](../src/betfair_results_downloader/secrets.py) for the full resolution rules.

**Minimum fields:**

```json
{
  "betfair": {
    "username": "your-betfair-username",
    "password": "your-betfair-password",
    "app_key": "your-betfair-app-key"
  },
  "user": {
    "user_id": "YourName",
    "enable_azure_sql": false,
    "dry_run": true
  },
  "paths": {
    "results_csv_dir": "/absolute/path/to/output/folder"
  }
}
```

See [Configuration Reference](configuration.md#configuration-reference) for the full schema including Azure SQL and the new `betfair.certs_dir` field for cert login.

---

## Betfair Certificate Enrollment

Cert-based login lets the app authenticate to Betfair **without any interactive step** — no browser, no prompts, no session timeouts mid-run. This is required for automated/scheduled use and is the approach Betfair officially supports for bot accounts. All download paths (`run`, `backfill`, scheduled mode) use cert-based auth.

### What a client certificate is (and why Betfair needs one)

A client certificate is a cryptographic identity card. You generate a matching **public certificate** (`.crt`) and **private key** (`.key`) locally. You upload the `.crt` to your Betfair account — Betfair stores it and trusts any request signed by the matching private key. The `.key` file stays on your machine and must never leave it.

Betfair's documented non-interactive login endpoint (`identitysso-cert.betfair.com/api/certlogin`) requires a mutually-authenticated TLS handshake using this cert pair. The `betfairlightweight` library handles the TLS plumbing automatically once you tell it where your cert directory lives.

> **⚠️ Never share, commit, or upload your `.key` file.** Treat it like a password. Anyone with the `.key` can authenticate as you. If you ever suspect it has leaked, generate a new pair and replace the enrolled cert on your Betfair account immediately.

### Prerequisites

- Betfair Exchange account with API access
- A registered **app key** (found in your Betfair Developer account)
- **Two-factor authentication enabled** on your Betfair account — Betfair will not accept a certificate upload without it

### Step 1 — Generate the cert pair

Pick a safe location. Prefer a **local, non-cloud-synced** directory such as `~/.betfair/certs` — cloud sync clients (OneDrive, iCloud) can evict files to online-only placeholders, which breaks non-interactive login until the file is re-downloaded. If you run scheduled downloads on more than one machine, generate or copy the pair to the same local path on each.

```bash
CERTS_DIR="$HOME/.betfair/certs"
mkdir -p "$CERTS_DIR"

openssl req -x509 -newkey rsa:2048 \
  -keyout "$CERTS_DIR/client-2048.key" \
  -out    "$CERTS_DIR/client-2048.crt" \
  -days 3650 -nodes -subj "/CN=betfair"
```

**Flag-by-flag:**

| Flag | Meaning |
|---|---|
| `req -x509` | Create a self-signed X.509 certificate (Betfair doesn't need a CA signature) |
| `-newkey rsa:2048` | Generate a new 2048-bit RSA key pair |
| `-keyout` | Output path for the private key |
| `-out` | Output path for the public cert |
| `-days 3650` | Valid for 10 years — long enough that you won't have to rotate mid-project |
| `-nodes` | "No DES" — do not encrypt the private key with a passphrase (required, since headless runs can't prompt) |
| `-subj "/CN=betfair"` | Non-interactive subject line; skips the prompt tour |

**File naming matters.** `betfairlightweight` looks for files named exactly **`client-2048.crt`** and **`client-2048.key`** in the directory you point at. Don't rename them.

Verify the files and permissions:

```bash
ls -l "$CERTS_DIR"
# -rw-r--r--  client-2048.crt
# -rw-------  client-2048.key   <-- note mode 600, readable only by you
```

### Step 2 — Upload the `.crt` to Betfair

1. Log in to [betfair.com](https://www.betfair.com) in a browser
2. Navigate to **My Account → My Security → Automated Login**
3. You'll be prompted to re-authenticate via 2FA
4. Click **Upload Certificate** and select **only** `client-2048.crt` (never upload the `.key`)
5. Betfair will display the SHA-256 fingerprint of the uploaded cert — you can cross-check it locally with:

   ```bash
   openssl x509 -in "$CERTS_DIR/client-2048.crt" -noout -fingerprint -sha256
   ```

6. Confirm the fingerprints match, then save

Enrollment is immediate — there is no waiting period.

### Step 3 — Tell the app where the certs live

Add the `certs_dir` field to the `betfair` section of your `credentials.json`:

```json
{
  "betfair": {
    "username": "...",
    "password": "...",
    "app_key": "...",
    "certs_dir": "~/.betfair/certs"
  }
}
```

The directory must contain both `client-2048.crt` and `client-2048.key`. Tilde expansion (`~/...`) is supported.

### Step 4 — Verify with `auth-test`

```bash
python -m betfair_results_downloader auth-test
```

Expected output on success:

```
Betfair auth-test (cert-based non-interactive login)
------------------------------------------------------------
Credentials source : /path/to/credentials.json
  username         : jo… (8 characters)
  app_key          : Ab… (16 characters)
  certs_dir        : /path/to/secrets/certs
  client-2048.crt  : OK
  client-2048.key  : OK

Attempting login()...
OK: session_token obtained (length=44)
OK: logout() clean
```

Exit code `0` means everything works. Any non-zero exit prints an actionable error.

### Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `betfair.certs_dir does not exist or is not a directory` | Path typo or wrong machine | Check the path resolves with `ls "$certs_dir"` |
| `Cert pair incomplete in <dir>. Missing: client-2048.key` | Key file got renamed, deleted, or never generated | Re-run the `openssl` command, or confirm the filename is exactly `client-2048.key` |
| `APIError: INVALID_USERNAME_OR_PASSWORD` | Wrong Betfair credentials, OR cert not yet enrolled on the account | Double-check username/password; re-verify the `.crt` upload in Betfair account settings |
| `APIError: CERT_AUTH_REQUIRED` | Account has cert login required but `auth-test` received only username/password | Confirm `certs_dir` is set in `credentials.json` and points at the directory containing both files |
| `FileNotFoundError: /certs` | `certs_dir` is unset and the library is falling back to its `/certs` default | Add `certs_dir` to the `betfair` block in `credentials.json` |
| 2FA prompt during upload step | Expected | Complete the 2FA challenge — Betfair requires it for every cert upload |
