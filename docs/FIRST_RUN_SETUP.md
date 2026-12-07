# First-run setup

HARK Standalone can accept a Gemini Live API key in its first-run wizard and store it
through an approved OS credential manager. The key is not written to `config.json`,
browser storage, or HARK logs.

## 1. Enable the OS credential manager

Install the optional integration:

```sh
python -m pip install -r requirements-standalone.txt
```

HARK accepts native Windows Credential Manager, macOS Keychain, Linux Secret Service,
and KWallet backends. It rejects plaintext/file-based keyring backends. On Linux, a
desktop Secret Service or KWallet session must be available to the HARK process. On Linux,
KWallet may also require the system dbus-python package; install it through your distribution's
package manager if the backend cannot load.

If no supported backend is available, HARK will not store the key in a plain-text
fallback. Use an existing environment variable (`GEMINI_LIVE_API_KEY`,
`GEMINI_API_KEY`, or `GOOGLE_API_KEY`) or the user-data `keys.json` pool instead.

## 2. Add the key

Open HARK Standalone. When no usable key is detected, the first-run dialog offers a
password field. Create a key in [Google AI Studio](https://aistudio.google.com/apikey),
paste it into HARK, and choose **Save securely**. HARK sends it to the local backend
over the loopback interface; the backend writes it to the OS credential manager and
never returns the secret in its response.

The setup write endpoints reject non-loopback clients and non-local origins. The key
can still be accessed by processes running as the same OS user; an OS keychain protects
stored credentials at rest, not against malware or a compromised user account.

## 3. Verify the connection

Choose **Test connection**. HARK requests the available Gemini Live models and reports
whether the configured credential can reach the API. A successful key save alone is
not treated as proof that the key works.

## Data boundary

Voice audio and session context that HARK sends for Live processing (including screen
captures when Vision is used) are sent to Google Gemini. Local settings and HARK-owned
runtime files remain in the local user-data directory. Tools that access the desktop,
files, clipboard, or MCP servers run under the permissions enabled in HARK.

Hermes Bridge mode continues to use the active Hermes profile's Secret Scope. This
Standalone keyring integration does not replace or modify Hermes credential handling.
