# Office WhatsApp Sender & Contact Manager

A lightweight, compact (`460 × 780 px` portrait), offline-first Windows desktop application designed for CA / professional offices.

## Key Features

- **Centralized Client Database (SQLite WAL mode):** Store, search, archive/restore, import (`.xlsx`/`.csv`), and export client contacts (**Name, PAN, Alt Mobile, Email, Group/Tag, Notes**). Supports `5,000+` clients with `< 50 ms` indexed search and optional shared LAN database path.
- **Windows Explorer Right-Click & SendTo Integration:** Per-user `HKCU` registration (`Send via Office WhatsApp` — no Admin required) plus Windows `SendTo` shortcut (`Office WhatsApp.lnk`) for direct multi-file selection on Windows 10 & 11.
- **Single-Instance Multi-File Coalescing:** Selecting 5 files in Explorer launches **one** window containing all 5 files via `QLocalServer`/`QLocalSocket` with a `350 ms` debounce buffer.
- **Safe Single-File PAN Auto-Selection (Never Auto-Send):**
  - 1 file with 1 unique PAN matched in DB → auto-checks that client and scrolls into view (never auto-sends).
  - 1 file with 1 unique PAN not in DB → shows `+ Add Client` pre-filled with that PAN.
  - 1 file with 2+ unique PANs → does not auto-select.
  - 2+ files (even with the same PAN) → does not auto-select.
  - 0 PANs → does not auto-select.
- **Pluggable WhatsApp & Email Sending Engine:**
  - **WhatsApp Desktop Mode (Default):** Opens `whatsapp://send?phone=...` (file-only by default — no forced message unless you select a template or type one) and copies attached files to clipboard (`CF_HDROP`) so staff press `Ctrl+V` → `Enter`. Zero API setup and zero ban risk.
  - **WhatsApp Business Cloud API (Optional):** Official Meta Graph API with Windows DPAPI-encrypted access token, retry/backoff, and approved template support.
  - **Email Sending (Yahoo Mail / SMTP):** Direct per-recipient SMTP sending with attachments (preset for Yahoo Mail SSL port 465, plus Gmail, Outlook/M365, Zoho, and Custom SMTP), DPAPI-encrypted App Password, optional BCC archive copy, and blank subject/body by default.
- **Built-In Auto-Updater:** Queries public GitHub Releases (no token needed), verifies `SHA256SUMS.txt` before executing, silently upgrades via Inno Setup while preserving `%APPDATA%\OfficeWhatsAppSender\data.db`, and relaunches.

## Local Development

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt pytest pyinstaller
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\python.exe -m app.main
```

*(Ensure `PYTHONPATH=src` or run `.\.venv\Scripts\python.exe src\app\main.py`.)*

## Building the Windows Installer (`.exe`)

Requires **Inno Setup 6** (`ISCC.exe`):

```powershell
.\build_exe.ps1
```

Outputs:
- `dist\OfficeWhatsAppSender-Setup-vX.Y.Z.exe`
- `dist\SHA256SUMS.txt`

## Publishing a Release via GitHub Actions

1. Create a **public** GitHub repository named `office-whatsapp-sender`.
2. Update `DEFAULT_GITHUB_REPO` in `src/app/config.py` (or configure it in **Settings → Auto-Updater**) to `<OWNER>/office-whatsapp-sender`.
3. Update `__version__` in `src/app/__init__.py` (and `pyproject.toml`).
4. Commit, tag, and push:

```powershell
git tag v1.0.0
git push origin main --tags
```

GitHub Actions automatically runs `pytest`, verifies the version matches the tag, builds the `.exe` installer, generates `SHA256SUMS.txt`, and publishes the GitHub Release.

## Privacy & Security

- Client databases (`*.db`), API credentials, `.env` files, and client spreadsheets/exports are excluded via `.gitignore`.
- WhatsApp Cloud API tokens are encrypted locally with Windows DPAPI (`crypt32`).
- Zero telemetry or third-party analytics.
- Downloaded updates are aborted immediately if SHA-256 verification fails.
