# HARK user data locations

HARK resolves one per-user storage root through `hark_paths.py`. The resolver is standard-library-only and does not depend on the directory from which HARK is launched.

## Default locations

| Platform | Default root |
|---|---|
| Windows | `%LOCALAPPDATA%\Hark` (falls back to `%APPDATA%\Hark`, then the user's Local AppData directory) |
| macOS | `~/Library/Application Support/Hark` |
| Linux | `$XDG_DATA_HOME/hark`, or `~/.local/share/hark` when XDG_DATA_HOME is unset or relative |

The root currently contains the Standalone config, local MCP definitions, API key-pool file, continuity data, event journal, and other HARK-owned runtime state. The exact subdirectories may evolve as storage is separated into config, data, cache, and state areas in a later change.

## Overrides and backwards compatibility

- `HARK_HOME` overrides the entire root. This preserves the existing unified-root behavior for users and scripts that already set it.
- `HARK_KEYS_PATH` overrides the API key-pool file.
- `HARK_MCP_CONFIG` overrides the MCP config file.
- If `HARK_HOME` is not set and the user's legacy `~/.hark` directory contains a recognized HARK file or data folder, HARK continues using that directory in place. It does not copy, migrate, or delete any files.
- If the new `keys.json` is absent but the legacy `~/.config/gemini-api/keys.json` exists, the pool continues reading the legacy file. A new file at the resolved HARK root takes precedence.

These rules are intentionally conservative: changing the default location must not make an existing profile look empty or cause an automatic move of credentials.

## Boundaries that remain machine- or host-dependent

This PR centralizes HARK-owned per-user storage. It does not make every capability identical across operating systems:

- Bundled assets are resolved relative to the installed package with `__file__`; these are installation resources, not user data.
- Workspace access remains scoped to the user-selected `project_root` and the active host workspace.
- Hermes Bridge mode continues to use Hermes' own profile home and secret scope. HARK must not relocate or rewrite Hermes-owned data.
- Browser discovery checks standard OS installation locations and PATH because browsers are installed by the operating system or the user.
- Temporary screenshots and TTS files use the operating system's temporary directory and are not persistent profile storage.
- Shell and desktop capabilities remain dependent on installed programs and OS APIs; unsupported capabilities must be reported instead of assumed.

## Privacy items deliberately not claimed as solved here

- The Brain API key setting, API key-pool file, and MCP server environment values can currently be persisted locally as plain values. The Brain API key is excluded from settings export, but this PR does not add OS credential-store encryption.
- The event journal can include serialized tool arguments. Keeping the journal on the user's machine does not make every recorded value safe to retain. A later privacy-focused change must minimize, redact, and let users control journal retention.
- A local data directory is not an access-control boundary against other processes running as the same OS user.

The next steps are to separate config/data/cache/state locations, add first-run setup and user-facing storage controls, then introduce credential-store support and a clear data-retention/export/delete interface.
