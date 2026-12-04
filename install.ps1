# Sheltie installer (Windows). Usage: powershell -File install.ps1 [-DryRun] [-Uninstall] [-NoHooks] [-WithHc] [-NoAutoUpdate] [-NoWrapClaude] [-Help]
#   -NoWrapClaude / SHELTIE_NO_WRAP_CLAUDE=1: do not put a claude function in the PowerShell profiles (Windows PowerShell 5.1
#   always, PowerShell 7 when pwsh is installed or its profile exists; under the Documents folder from
#   [Environment]::GetFolderPath('MyDocuments'), SHELTIE_DOCUMENTS overrides it for tests). The function runs `sheltie run claude`
#   so typing claude gives the phone send/view features. Default: ask on a console (Y), apply when there is none. -NoWrapClaude is
#   kept as config wrap_claude: false: reinstall then neither asks nor adds, and removes an old block (delete the key to be asked again).
#   The function lives only between `# >>> sheltie: claude >>>` and `# <<< sheltie: claude <<<` and -Uninstall removes just that.
#   A profile is only written when the execution policy of the shell that reads it allows profiles (RemoteSigned, Unrestricted, Bypass; Process scope ignored, all
#   Undefined = Restricted on a Windows client). Otherwise a one-line note is printed, an old block is removed, and the policy is never changed.
#   Tests replace the lookup with SHELTIE_TEST_EXEC_POLICY, SHELTIE_TEST_EXEC_POLICY_7, SHELTIE_TEST_PRODUCT_TYPE.
#   Symlinked profiles are not touched. Original claude once: $env:SHELTIE_NO_WRAP=1 or & (Get-Command claude -CommandType Application).
#   -Update (auto-update) never touches the profiles.
#   -NoAutoUpdate: turn off server auto-update (config auto_update: false; kept on reinstall).
#   -Update: called by the server's auto-update, not by people. Replaces the server with SHELTIE_SRC keeping config, token
#   and devices, skips tailscale/pairing/hc install, re-registers hooks, restarts the task. If the new version does not
#   answer /api/health within SHELTIE_UPDATE_WAIT seconds (default 120) it restores sheltie.py.prev. The result goes to
#   update_status.json in the config folder. SHELTIE_TASK (task name, default Sheltie): for tests, so a test task does not
#   collide with the real one; the test task's server also gets USERPROFILE/LOCALAPPDATA/SHELTIE_TASK/SHELTIE_ENV_KEY.
#   Via irm | iex no arguments can be passed: use SHELTIE_UNINSTALL=1 / SHELTIE_DRY_RUN=1 instead.
#   Env: SHELTIE_SRC (server file https URL or local path; default: server\ next to this file, else the latest server release),
#   SHELTIE_HC (hc.exe path), SHELTIE_PORT (default 8790), SHELTIE_PYTHON (python.exe path),
#   SHELTIE_TAILSCALE (tailscale CLI path), SHELTIE_SKIP_TAILSCALE=1 (skip tailscale check/serve/pair; for tests),
#   SHELTIE_HEALTH_TRIES (health check attempts, default 10), SHELTIE_STOP_WAIT (seconds to wait for the old
#   server to free its port before killing it, default 15)
#   herdr-core (hc) is optional. Without it hooks, approvals, transcripts and new Claude Code, Codex, Antigravity, Gemini CLI, Copilot, Cursor, OpenCode, Qwen Code and Grok
#   sessions (ACP) work; the live terminal view, key input, `sheltie run` and Amp sessions need hc. An hc already
#   installed is found and used.
#   -WithHc / SHELTIE_WITH_HC=1: when hc.exe is missing, download the pinned herdr-core zip, check it against the
#   SHA256 below and install it into %LOCALAPPDATA%\Programs\herdr-core (failure never stops this install).
#   -NoHc / SHELTIE_NO_HC=1: old option, still accepted; it does nothing now except win over -WithHc.
#   If the original URL (HC_BASE_URL) fails to download or the hash differs, the same file is fetched from our
#   mirror (HC_MIRROR_URL) and checked against the same hash.
#   SHELTIE_HC_URL / SHELTIE_HC_SHA256: override that zip source (https URL or local file, http refused; no mirror
#   fallback) and its expected hash (for tests).
#   Uninstall never removes herdr-core.
#   Also creates %LOCALAPPDATA%\sheltie\bin\sheltie.cmd (run: sheltie run gemini) and adds that folder to the
#   user PATH (HKCU\Environment, or the key in SHELTIE_ENV_KEY; for tests). Uninstall removes both.
# The server starts at logon via Task Scheduler ("Sheltie") in the desktop session, non-elevated.
# This file must stay pure ASCII with no BOM: irm | iex chokes on a BOM, and PS 5.1 -File reads BOM-less files as cp949.
# User-facing Korean text lives in $MSG below as Base64 of UTF-8 bytes; the English text is plain ASCII in $MSG_EN (language: SHELTIE_LANG=en|ko, else the UI culture).
& {
  try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch {}
  $ProgressPreference = 'SilentlyContinue'
  $global:HRCode = 0

  # Pinned herdr-core version. If you change it, change server/sheltie.py HC_TESTED_VERSIONS too; measurements live in docs/plans/standalone-runner.md.
  $HC_PIN_VERSION = '0.1.21'
  $HC_SHA_WIN = 'a8984634c35b58ba82d0aec078d5a5e6004da01d5a25b3daf822ab5e31c7312b'
  $HC_BASE_URL = "https://releases.herdr.dev/core/$HC_PIN_VERSION"
  # Mirror used when the original URL fails (same file names and hashes). Must equal HC_MIRROR_URL in install.sh (tested).
  $HC_MIRROR_URL = "https://github.com/hyperfocuslab/sheltie/releases/download/hc-$HC_PIN_VERSION"
  # Default source of the server file: the latest server release asset (ops/release-server.sh), so only released code is
  # installed. It must match the sha256 in manifest.json next to it. Change only this line if the repo is renamed.
  $DEFAULT_SRC = 'https://github.com/hyperfocuslab/sheltie/releases/latest/download/sheltie.py'
  $TASK = $env:SHELTIE_TASK
  if (-not $TASK) { $TASK = 'Sheltie' }
  # Result file of server auto-update (-Update) in the config folder. Same as UPDATE_STATUS_FILE in server/sheltie.py (tested).
  $UPDATE_STATUS_NAME = 'update_status.json'
  $LOCAL = $env:LOCALAPPDATA
  if (-not $LOCAL) { $LOCAL = Join-Path $env:USERPROFILE 'AppData\Local' }
  $DATA = Join-Path $LOCAL 'sheltie'
  $SERVER = Join-Path $DATA 'sheltie.py'
  $WEB_DIR = Join-Path $DATA 'web'  # web screen files (server/sheltie.py web_root: next to the server file)
  $TASK_COPY = Join-Path $DATA 'windows-task.xml'
  $LOGFILE = Join-Path $DATA 'sheltie.log'
  $CONFIG_DIR = Join-Path $env:USERPROFILE '.config\sheltie'
  $CONFIG = Join-Path $CONFIG_DIR 'config.json'
  # Previous install paths: moved and cleaned up on install.
  $OLD_TASK = 'Sheltie herdr-remote'
  $OLD_DATA = Join-Path $LOCAL 'herdr-remote'
  $OLD_SERVER = Join-Path $OLD_DATA 'herdr_remote.py'
  $OLD_CONFIG_DIR = Join-Path $env:USERPROFILE '.config\herdr-remote'
  $OLD_SERVER_NAME = 'herdr_remote.py'
  $DRY = $false
  $MODE = 'install'
  $NOHOOKS = $false
  $NOHC = $false
  $WITHHC = $false
  $NOAUTO = $false
  $NOWRAP = $false
  $CMD_DIR = Join-Path $DATA 'bin'
  $CMD_PATH = Join-Path $CMD_DIR 'sheltie.cmd'
  $CMD_MARK = 'rem sheltie-command'
  $ENVKEY = $env:SHELTIE_ENV_KEY
  if (-not $ENVKEY) { $ENVKEY = 'HKCU:\Environment' }
  Remove-Item Env:SHELTIE_CONFIG -ErrorAction SilentlyContinue

  # ---- user-facing messages: Base64 of UTF-8 text, {0} {1} are -f placeholders. Keep keys in sync with T calls.
  # messages begin
  $MSG = @{
    xml_comment = 'PCEtLSBpbnN0YWxsLnBzMeydtCBA4oCmQCDsnpDrpqzrpbwg7LGE7JuMIFVURi0xNuycvOuhnCDsoIDsnqXtlZjqs6Agc2NodGFza3MgL0NyZWF0ZSAvWE1M66GcIOuTseuhne2VnOuLpC4gaW5zdGFsbC5wczEg7JWI7J2YIOuCtOyepSDsgqzrs7jqs7wg6rCZ7JWE7JW8IO2VnOuLpCjthYzsiqTtirjqsIAg67mE6rWQKS4gLS0+' # XML comment line
    xml_desc = 'U2hlbHRpZSDshJzrsoQuIOuhnOq3uOyYqO2VmOuptCDrjbDsiqTtgazthrEg7IS47IWY7JeQ7IScIOyLnOyeke2VnOuLpC4=' # task description
    help1 = 'U2hlbHRpZSDshKTsuZjquLAoV2luZG93cykuIOyCrOyaqTogcG93ZXJzaGVsbCAtRmlsZSBpbnN0YWxsLnBzMSBbLURyeVJ1bl0gWy1Vbmluc3RhbGxdIFstSGVscF0=' # help line 1
    help2 = 'ICBpZXjroZwg64+M66a0IOuVjOuKlCDsnbjsnpDrpbwg66q7IOyjvOuvgOuhnCBTSEVMVElFX1VOSU5TVEFMTD0xIOuhnCDsoJzqsbDtlaAg7IiYIOyeiOuLpC4=' # help line 2
    help3 = 'ICDtmZjqsr3rs4DsiJg6IFNIRUxUSUVfU1JDLCBTSEVMVElFX0hDLCBTSEVMVElFX1BPUlQo6riw67O4IDg3OTApLCBTSEVMVElFX1BZVEhPTiw=' # help line 3
    help4 = 'ICBTSEVMVElFX1RBSUxTQ0FMRSwgU0hFTFRJRV9TS0lQX1RBSUxTQ0FMRT0xLCBTSEVMVElFX0hFQUxUSF9UUklFUyjquLDrs7ggMTAp' # help line 4
    unknown_opt = '7JWMIOyImCDsl4bripQg7Ji17IWYOiB7MH0gKC1EcnlSdW4sIC1Vbmluc3RhbGwp' # unknown option
    port_nan = 'U0hFTFRJRV9QT1JU64qUIOyIq+yekOyXrOyVvCDtlZzri6Q6IHswfQ==' # port must be numeric
    port_range = '7Y+s7Yq4IOuylOychOuKlCAxfjY1NTM1OiB7MH0=' # port range
    no_task = 'KOuTseuhneuQnCDsnpHsl4XsnbQg7JeG64ukKQ==' # no registered task
    serve_off_fail = 'dGFpbHNjYWxlIHNlcnZlIO2VtOygnCDsi6TtjKgo7J2066+4IOyXhuydhCDsiJgg7J6I64ukKQ==' # serve off failed
    dry_delete = 'KyDsgq3soJwgezB9IHsxfQ==' # dry-run delete
    uninstalled = '7ZW07KCcIOyZhOujjC4g7ISk7KCV6rO8IO2GoO2BsOydgCDrgqjqsrzri6Q6IHswfSAo7KeA7Jqw66Ck66m0IOyngeygkSDsgq3soJwp' # uninstall done
    win_only = 'V2luZG93c+yXkOyEnOunjCDshKTsuZjtlaAg7IiYIOyeiOuLpC4=' # Windows only
    no_python = 'cHl0aG9u7J20IOyXhuuLpC4gaHR0cHM6Ly93d3cucHl0aG9uLm9yZy9kb3dubG9hZHMvIOyXkOyEnCAzLjkg7J207IOB7J2EIOyEpOy5mO2VnCDrkqQg64uk7IucIOyLpO2Wie2VtOudvCjshKTsuZgg7ZmU66m07JeQ7IScICdBZGQgcHl0aG9uLmV4ZSB0byBQQVRIJ+ulvCDsvJzrnbwpLiDri6Trpbgg7JyE7LmY66m0IFNIRUxUSUVfUFlUSE9OPTzqsr3roZw+66GcIOyVjOugpOykmOudvC4=' # python missing
    old_python = 'cHl0aG9u7J20IDMuOeuztOuLpCDrgq7ri6QoezB9KS4gcHl0aG9uLm9yZ+yXkOyEnCDsg4gg67KE7KCE7J2EIOyEpOy5mO2VtOudvC4=' # python too old
    no_hc = 'aGMoaGVyZHItY29yZSnqsIAg7JeG64ukLiDrqLzsoIAgaGVyZHItY29yZeulvCDshKTsuZjtlbTrnbw6IHBvd2Vyc2hlbGwgLWMgImlybSBodHRwczovL3JlbGVhc2VzLmhlcmRyLmRldi9jb3JlL2luc3RhbGwucHMxIHwgaWV4IiAo7ISk7LmY65CY66m0ICVMT0NBTEFQUERBVEElXFByb2dyYW1zXGhlcmRyLWNvcmVcaGMuZXhl6rCAIOyDneq4tOuLpCkuIOuLpOuluCDsnITsuZjrqbQgU0hFTFRJRV9IQz086rK966GcPuuhnCDslYzroKTspJjrnbwu' # hc missing
    no_ts = 'dGFpbHNjYWxl7J20IOyXhuuLpC4gaHR0cHM6Ly90YWlsc2NhbGUuY29tL2Rvd25sb2FkIOyXkOyEnCDshKTsuZjtlZjqs6Ag66Gc6re47J247ZWcIOuSpCDri6Tsi5wg7Iuk7ZaJ7ZW06528Lg==' # tailscale missing
    ts_logged_out = 'dGFpbHNjYWxl7J20IOuhnOq3uOyduOuPvCDsnojsp4Ag7JWK64ukLiBUYWlsc2NhbGUg7JWx7J2EIOyXtOyWtCDroZzqt7jsnbjtlZwg65KkIOuLpOyLnCDsi6TtlontlbTrnbwu' # tailscale logged out
    src_https = '7ISc67KEIO2MjOydvOydgCBodHRwc+uhnOunjCDrsJvripTri6Q6IHswfQ==' # https only
    dry_mkdir = 'KyDtj7TrjZQg66eM65Ok6riwIHswfQ==' # dry-run mkdir
    dry_copy = 'KyDrs7XsgqwgezB9IC0+IHsxfQ==' # dry-run copy
    dl_fail = '7ISc67KEIO2MjOydvOydhCDrsJvsp4Ag66q77ZaI64ukOiB7MH0=' # download failed
    src_missing = '7ISc67KEIO2MjOydvOydtCDsl4bri6Q6IHswfQ==' # source missing
    src_empty = '67Cb7J2AIOyEnOuyhCDtjIzsnbzsnbQg67mE7Ja0IOyeiOuLpDogezB9' # source empty
    src_badpy = '67Cb7J2AIOyEnOuyhCDtjIzsnbzsnbQg7Jis67CU66W4IO2MjOydtOyNrOydtCDslYTri4jri6Q6IHswfQ==' # source not valid python
    dry_init = 'KyB7MH0gezF9IGluaXQ=' # dry-run init
    cfg_read = '7ISk7KCVIO2MjOydvOydhCDsnb3sp4Ag66q77ZaI64ukOiB7MH0=' # config read failed
    cfg_write = '7ISk7KCVIO2MjOydvOydhCDqs6DsuZjsp4Ag66q77ZaI64ukOiB7MH0=' # config write failed
    dry_xml = 'KyB7MH0g7J6R7ISxKHB5dGhvbnc9ezF9LCBzZXJ2ZXI9ezJ9LCBsb2c9ezN9KQ==' # dry-run task xml
    xml_fail = '7J6R7JeFIFhNTOydhCDrp4zrk6Tsp4Ag66q77ZaI64ukLg==' # task xml failed
    create_fail = '7J6R7JeFIOyKpOy8gOykhOufrOyXkCDrk7HroZ3tlZjsp4Ag66q77ZaI64ukLiDsp4HsoJEg7Iuk7ZaJ7ZW0IOu0kOudvDogc2NodGFza3MgL0NyZWF0ZSAvVE4gInswfSIgL1hNTCAiezF9IiAvRg==' # schtasks create failed
    run_fail = '7J6R7JeF7J2EIOyLnOyeke2VmOyngCDrqrvtlojri6QuIOyngeygkSDsi6TtlontlbQg67SQ6528OiBzY2h0YXNrcyAvUnVuIC9UTiAiezB9IiAo66Gc6re4IO2ZleyduDogezF9KQ==' # schtasks run failed
    funnel1 = 'dGFpbHNjYWxlIEZ1bm5lbOydtCDtj6ztirggezB97JeQIOy8nOyguCDsnojri6QuIOydtOuMgOuhnOuptCDshJzrsoTqsIAg7J247YSw64S37JeQIOqzteqwnOuQnOuLpC4=' # funnel on
    funnel2 = 'RnVubmVs7J2EIOuBiCDrkqQg64uk7IucIOyLpO2Wie2VtOudvDogezB9IGZ1bm5lbCAtLWh0dHBzPXsxfSBvZmY=' # funnel off hint
    funnel3 = 'KOyngOq4iCDshKTsoJUg67O06riwOiB7MH0gZnVubmVsIHN0YXR1cyk=' # funnel status hint
    serve_exists = 'dGFpbHNjYWxlIHNlcnZl6rCAIOydtOuvuCDshKTsoJXrj7wg7J6I64ukKDp7MH0pLg==' # serve already set
    serve_fail = 'dGFpbHNjYWxlIHNlcnZlIOyEpOygleyXkCDsi6TtjKjtlojri6QuIFRhaWxzY2FsZSDqtIDrpqwg7L2Y7IaUKEROUyDtg60p7JeQ7IScIEhUVFBTIOyduOymneyEnOulvCDsvLDripTsp4Ag7ZmV7J247ZWY6rOgLCDsp4HsoJEg7Iuk7ZaJ7ZW0IOu0kOudvDogezB9IHNlcnZlIC0tYmcgLS1odHRwcz17MX0gaHR0cDovLzEyNy4wLjAuMTp7MX0=' # serve failed
    ts_skipped = 'KHRhaWxzY2FsZSDqsbTrhIjrnIAp' # tailscale skipped
    dry_health = 'KyBHRVQgaHR0cDovLzEyNy4wLjAuMTp7MH0vYXBpL2hlYWx0aCAo7Yag7YGwIOyduOymnSk=' # dry-run health
    no_health = '7ISc67KE6rCAIOydkeuLte2VmOyngCDslYrripTri6QuIOuhnOq3uOulvCDtmZXsnbjtlbTrnbw6IEdldC1Db250ZW50IC1UYWlsIDMwICJ7MH0i' # server not responding
    health_ok = '7ISc67KEIOuPmeyekSDtmZXsnbgo7Y+s7Yq4IHswfSku' # server ok
    dry_pair = 'KyB7MH0gezF9IHBhaXI=' # dry-run pair
    pair_fail = '7ISk7LmY64qUIOuBneuCrOyngOunjCBwYWlyIOuqheugueydtCDsl4bqsbDrgpgg7Iuk7Yyo7ZaI64ukLiDshJzrsoTrpbwg7LWc7IugIOuyhOyghOycvOuhnCDrsJvslYQg64uk7IucIOyLpO2Wie2VmOqxsOuCmCwg7JWx7JeQIOyjvOyGjOyZgCDthqDtgbAoezB9KeydhCDsp4HsoJEg7J6F66Cl7ZW06528Lg==' # pair failed
    pair_skipped = 'KHRhaWxzY2FsZSDsl4bsnbQg7ISk7LmY7ZW07IScIHBhaXLripQg6rG064SI65yAKQ==' # pair skipped
    no_hc_done1 = 'aGVyZHItY29yZSDsl4bsnbQg7ISk7LmY7ZaI64ukLiDtm4XCt+yKueyduMK37KeI66y4IOuLtcK364yA7ZmUIOuztOq4sOyZgCDtj7Dsl5DshJwgQ2xhdWRlIENvZGXCt0NvZGV4wrdBbnRpZ3Jhdml0ecK3R2VtaW5pIENMScK3Q29waWxvdMK3Q3Vyc29ywrdPcGVuQ29kZcK3UXdlbiBDb2RlwrdHcm9rIOyDiCDshLjshZjsnYAg6re464yA66GcIOuQnOuLpC4=' # installed without hc
    no_hc_done2 = '7Iuk7Iuc6rCEIO2EsOuvuOuEkCDtmZTrqbQsIO2CpCDsnoXroKUsIHNoZWx0aWUgcnVuLCBBbXAg7IS47IWY7J2AIGhlcmRyLWNvcmXqsIAg7ZWE7JqU7ZWY64ukOiDshKTsuZjquLDrpbwgLVdpdGhIY+uhnCDri6Tsi5wg7Iuk7ZaJKGlybeycvOuhnCDshKTsuZjtlojsnLzrqbQgJGVudjpTSEVMVElFX1dJVEhfSEM9JzEnIOuSpOyXkCDqsJnsnYAg7ZWcIOykhCku' # what needs hc
    hk_skip = 'KHswfTogezF9IOyXhuydjCwg7ZuFIOqxtOuEiOucgCk=' # hk_skip
    hk_added = 'ezB9ezF9IO2bhSDrk7HroZ06IHsyfQ==' # hk_added
    hk_updated = 'ezB9ezF9IO2bhSDqsLHsi6A6IHsyfQ==' # hk_updated
    hk_unchanged = 'ezB9IO2bheydtCDsnbTrr7gg65Ox66Gd64+8IOyeiOuLpDogezF9' # hk_unchanged
    hk_removed = 'ezB9ezF9IO2bhSDtlbTsoJw6IHsyfSAo67Cx7JeFIHsyfS5zaGVsdGllLWJhayDsnYAg64Ko6ri064ukKQ==' # hk_removed
    hk_absent = 'ezB9OiDsmrDrpqwg7ZuF7J20IOyXhuuLpCh7MX0p' # hk_absent
    hk_broken = '6rK96rOgOiB7MH0g7J20IOyYrOuwlOuluCBKU09O7J20IOyVhOuLiOudvCDqsbTrk5zrpqzsp4Ag7JWK7JWY64ukLiDqs6DsuZwg65KkIOuLpOyLnCDsi6TtlontlbTrnbwu' # hk_broken
    hk_fail = '6rK96rOgOiB7MH0g7ZuFIOyymOumrOyXkCDsi6TtjKjtlojri6QoezF9KS4g7ISk7LmY64qUIOqzhOyGje2VnOuLpC4=' # hk_fail
    hk_nopy = 'cHl0aG9u7J20IOyXhuyWtCDsl5DsnbTsoITtirgg7ZuF7J2AIOq3uOuMgOuhnOuLpC4gJVVTRVJQUk9GSUxFJVwuY2xhdWRlXHNldHRpbmdzLmpzb24sICVVU0VSUFJPRklMRSVcLmNvZGV4XGhvb2tzLmpzb24sICVVU0VSUFJPRklMRSVcLnF3ZW5cc2V0dGluZ3MuanNvbiDsl5DshJwgJ3NoZWx0aWUucHknIGhvb2sg7ZWt66qp7J2ELCAlVVNFUlBST0ZJTEUlXC5jb25maWdcb3BlbmNvZGVccGx1Z2luc1xzaGVsdGllLmpzIOulvCDsp4HsoJEg7KeA7JuM6528Lg==' # hk_nopy
    hk_off = 'KC1Ob0hvb2tzOiDtm4Ug65Ox66GdIOqxtOuEiOucgCk=' # hk_off
    hk_restart = 'Q2xhdWRlIENvZGXCt0NvZGV4wrdRd2VuIENvZGXCt09wZW5Db2Rl66W8IOyDiOuhnCDsi5zsnpHtlbTslbwg7ZuF7J20IOyggeyaqeuQnOuLpC4=' # hk_restart
    cx_trust_dry = 'KGRyeS1ydW4pIENvZGV47JeQIFNoZWx0aWUg7ZuFIOyLoOuisCDrk7HroZ0oY29kZXggYXBwLXNlcnZlcik=' # cx_trust_dry
    cx_trust_fail = '6rK96rOgOiBDb2RleOyXkCBTaGVsdGllIO2bhSDsi6DrorDrpbwg65Ox66Gd7ZWY7KeAIOuqu+2WiOuLpCh7MH0pLiBDb2RleCBDTEnsl5DshJwgL2hvb2tzLCBDb2RleCDslbHsnYAg7ISk7KCV7J2YIO2bhSDtmZTrqbTsl5DshJwgU2hlbHRpZSDtm4XsnYQg7Iq57J247ZW06528Lg==' # cx_trust_fail
    help5 = 'ICAtTm9Ib29rczogQ2xhdWRlIENvZGXCt0NvZGV4wrdRd2VuIENvZGUg7ZuF6rO8IE9wZW5Db2RlIO2UjOufrOq3uOyduCDrk7HroZ0o7ZW07KCcKeydhCDqsbTrhIjrnIAuIGhj6rCAIOyXhuyWtOuPhCDshKTsuZjripQg6rOE7IaN7ZWc64ukKOqzteyLnSDtm4XsnLzroZzrp4wg64+Z7J6RKS4=' # help5
    port_busy = '7Y+s7Yq4IHswfeydhCjrpbwpIOuLpOuluCDtlITroZzqt7jrnqjsnbQg6rOE7IaNIOyTsOqzoCDsnojri6QuIOq3uCDtlITroZzqt7jrnqjsnYQg64GE6rOgIOuLpOyLnCDsi6TtlontlbTrnbwu' # port still in use
    old_health = '7JibIOyEnOuyhOqwgCDslYTsp4Eg7J2R64u17ZWc64ukLiDsg4gg7ISc67KE66W8IOq4sOuLpOumrOuKlCDspJEuLi4=' # old server answered
    unexpected = '7JiI7IOB7ZWY7KeAIOuqu+2VnCDsmKTrpZg6IHswfQ==' # unexpected error
    mig_found = '7J207KCEIOyEpOy5mOulvCDssL7slZjri6QuIOyEnOu5hOyKpOulvCDrgrTrpqzqs6Ag7IOIIOychOy5mOuhnCDsmK7quLTri6Qu' # previous install found
    mig_keep = '6rK96rOgOiB7MH0g7J20IOydtOuvuCDsnojslrQg7J207KCEIOyEpOyglSh7MX0p7J2AIOyYruq4sOyngCDslYrqs6Ag6re464yA66GcIOuRlOuLpC4=' # new config exists, old kept
    mig_dry_mv = 'KyDsnbTrj5kgezB9IC0+IHsxfSAo7JWI7J2YIOqyveuhnOuPhCDsg4gg7Y+0642U66GcKQ==' # dry-run config move
    mig_fail = '7J207KCEIOyEpOyglSDtj7TrjZTrpbwg7Jiu6riw7KeAIOuqu+2WiOuLpDogezB9IC0+IHsxfS4g7JWE66y06rKD64+EIOyngOyasOyngCDslYrslZjri6QuIOq2jO2VnOydhCDtmZXsnbjtlZjqs6Ag64uk7IucIOyLpO2Wie2VtOudvC4=' # config move failed
    mig_fix_fail = '7ISk7KCVIO2PtOuNlOuKlCDsmK7qsrzsp4Drp4wg7JWI7J2YIOqyveuhnOulvCDqs6DsuZjsp4Ag66q77ZaI64ukOiB7MH0gKGFwbnNfa2V5X3BhdGgg65Ox7J2EIHsxfSDroZwg7KeB7KCRIOqzoOyzkOudvCk=' # config path fix failed
    mig_moved = '7ISk7KCV7J2EIOyYruqyvOuLpDogezB9IC0+IHsxfQ==' # config moved
    mig_link = 'ezB9IOqwgCDrp4Htgazri6QuIOunge2BrCDrjIDsg4Eg7Y+0642U66W8IHsxfSDroZwg7Jiu6riw6rGw64KYIHsxfSDrp4Htgazrpbwg7IOI66GcIOunjOuToCDrkqQg64uk7IucIOyLpO2Wie2VtOudvC4=' # old config is a link
    mig_hooks_left = '6rK96rOgOiDtm4XsnbQg7JWE7KeBIOydtOyghCDshJzrsoQg7YyM7J287J2EIOu2gOuluOuLpCh7MH0pLiB7MX0g7J2AIOyngOyasOyngCDslYrslZjri6QuIO2bheqzvCDtlajqu5ggaW5zdGFsbC5wczHsnYQg64uk7IucIOyLpO2Wie2VmOqxsOuCmCDqt7gg7YyM7J287JeQ7IScICd7Mn0nIGhvb2sg7ZWt66qp7J2EIOyngOybjOudvC4=' # old hooks left
    help6 = 'ICAtV2l0aEhjOiBoYyhoZXJkci1jb3JlKeqwgCDsl4bsnLzrqbQg6rOg7KCVIOuyhOyghOydhCDrsJvslYQg7ZW07Iuc66W8IO2ZleyduO2VmOqzoCDshKTsuZjtlZzri6Qo7ZmY6rK967OA7IiYIFNIRUxUSUVfV0lUSF9IQz0xKS4g6riw67O47J2AIOuwm+yngCDslYrripTri6Qo7JeG7Ja064+EIEFDUOuhnCDrkJjripQg7JeQ7J207KCE7Yq4IOyDiCDshLjshZjsnYAg65Cc64ukKS4gLU5vSGPCt1NIRUxUSUVfTk9fSEM9MeydgCDsmIjsoIQg7Ji17IWYKOuwm+q4sOunjCDtlZzri6QpLg==' # help line 6
    hc_skip = 'KGhlcmRyLWNvcmUg7J6Q64+ZIOyEpOy5mCDqsbTrhIjrnIAp' # hc auto-install skipped
    hc_fail = 'aGVyZHItY29yZSDsnpDrj5kg7ISk7LmY66W8IOuquyDtlojri6QoezB9KS4=' # hc auto-install failed
    hc_http = 'aGVyZHItY29yZeuKlCBodHRwc+uhnOunjCDrsJvripTri6Q6IHswfQ==' # hc download https only
    hc_dry = 'KyBoZXJkci1jb3JlIHswfSDshKTsuZgoezF9KQ==' # dry-run hc install
    hc_installing = 'aGVyZHItY29yZSB7MH0g7J2EIOyEpOy5mO2VnOuLpCh7MX0p' # hc installing
    hc_dl = '67Cb7KeAIOuqu+2WiOuLpDogezB9' # hc installer download failed
    hc_nofile = '7YyM7J287J20IOyXhuuLpDogezB9' # hc installer file missing
    hc_sum = '7LK07YGs7ISsIOu2iOydvOy5mDog67Cb7J2AIO2MjOydvOydtCDsmIjsg4Hqs7wg64uk66W064uk' # hc checksum mismatch
    hc_noarch = 'KGhlcmRyLWNvcmUg7J6Q64+ZIOyEpOy5mCDqsbTrhIjrnIA6IOydtCBDUFXsmqkg67mM65Oc6rCAIOyXhuuLpCk=' # hc no build for this CPU
    hc_nosum = '6rKA7Kad7ZWgIOyytO2BrOyErOydtCDsl4bri6Q=' # hc no checksum
    hc_extract = '7JWV7LaV7J2EIO2SgOyngCDrqrvtlojri6Q=' # hc extract failed
    hc_nocore = '67Cb7J2AIOustuydjOyXkCBoZXJkci1jb3Jl6rCAIOyXhuqxsOuCmCDrtojsmYTsoITtlZjri6Q=' # hc bundle incomplete
    hc_norun = '67Cb7J2AIGhlcmRyLWNvcmXqsIAg7J20IOq4sOq4sOyXkOyEnCDsi6TtlonrkJjsp4Ag7JWK64qU64uk' # hc does not run
    hc_copy = 'ezB9IOyXkCDshKTsuZjtlZjsp4Ag66q77ZaI64uk' # hc copy failed
    hc_mirror = 'aGVyZHItY29yZeulvCDsm5Drnpgg7KO87IaM7JeQ7IScIOuquyDrsJvslZjri6QoezB9KS4g66+465+s7JeQ7IScIOuwm+uKlOuLpCh7MX0p' # hc primary failed, trying mirror
    hc_dry_mirror = 'KyAgIOyLpO2MqO2VmOuptCDrr7jrn6zsl5DshJwg67Cb6riwKHswfSk=' # dry-run hc mirror
    hc_nohc = '7ISk7LmYIOuSpOyXkOuPhCBoY+ulvCDssL7sp4Ag66q77ZaI64uk' # hc still missing
    cmd_foreign = 'ezB9IOqwgCDsnbTrr7gg7J6I6rOgIFNoZWx0aWXqsIAg66eM65OgIO2MjOydvOydtCDslYTri4jrnbwg6rG065Oc66as7KeAIOyViuyVmOuLpC4gc2hlbHRpZSDrqoXroLnsnYAg66eM65Ok7KeAIOyViuyVmOuLpC4=' # sheltie.cmd foreign
    cmd_dry = 'KyB7MH0g7J6R7ISxKHNoZWx0aWUgcnVuIDzsl5DsnbTsoITtirg+KQ==' # dry-run sheltie.cmd
    cmd_fail = 'c2hlbHRpZSDrqoXroLnsnYQg66eM65Ok7KeAIOuqu+2WiOuLpDogezB9' # sheltie.cmd failed
    hc_path_added = '7IKs7Jqp7J6QIFBBVEjsl5AgezB9IOulvCDstpTqsIDtlojri6QuIOyDiCDthLDrr7jrhJDrtoDthLAgaGPqsIAg7J6h7Z6M64ukLg==' # hc folder added to PATH
    cmd_path_added = '7IKs7Jqp7J6QIFBBVEjsl5AgezB9IOulvCDstpTqsIDtlojri6QuIOyDiCDthLDrr7jrhJDsnYQg7Je07Ja07JW8IHNoZWx0aWUg66qF66C57J20IOyeoe2ejOuLpC4=' # PATH entry added
    cmd_path_dry = 'KyDsgqzsmqnsnpAgUEFUSOyXkCB7MH0g7LaU6rCA' # dry-run PATH add
    cmd_path_dry_rm = 'KyDsgqzsmqnsnpAgUEFUSOyXkOyEnCB7MH0g7KCc6rGw' # dry-run PATH remove
    upd_start = 'U2hlbHRpZSDshJzrsoQg7JeF642w7J207Yq4OiB7MH0gLT4gezF9' # update start
    upd_abort = '7JeF642w7J207Yq4IOykkeuLqDogezB9' # update aborted
    upd_nocfg = '7ISk7KCV7J20IOyXhuuLpDogezB9' # update: no config
    upd_noserver = '7ISk7LmY65CcIOyEnOuyhCDtjIzsnbzsnbQg7JeG64ukOiB7MH0=' # update: no installed server
    upd_nosrc = '7IOIIOyEnOuyhCDtjIzsnbzsnbQg7JeG64ukOiB7MH0=' # update: no new server file
    upd_badpy = '7IOIIOyEnOuyhCDtjIzsnbzsnbQg7Jis67CU66W4IO2MjOydtOyNrOydtCDslYTri4jri6Q6IHswfQ==' # update: new server not valid python
    upd_nover = '7IOIIOyEnOuyhCDtjIzsnbzsl5AgU0VSVkVSX1ZFUlNJT07snbQg7JeG64ukOiB7MH0=' # update: no SERVER_VERSION
    upd_down = '67KE7KCE7J20IOyYrOudvOqwgOyngCDslYrripTri6QoezB9IC0+IHsxfSk=' # update: version not higher
    upd_token = '7ISk7KCV7JeQ7IScIO2GoO2BsOydhCDsnb3sp4Ag66q77ZaI64ukOiB7MH0=' # update: token unreadable
    upd_keep = '7KeA6riIIOyEnOuyhOulvCDrs7TqtIDtlZjsp4Ag66q77ZaI64ukOiB7MH0=' # update: could not keep .prev
    upd_place = '7IOIIOyEnOuyhCDtjIzsnbzsnYQg65GQ7KeAIOuqu+2WiOuLpDogezB9' # update: could not place new server
    upd_portbusy = '7J207KCEIOyEnOuyhOqwgCDtj6ztirggezB97J2EKOulvCkg64aT7KeAIOyViuyVhCDri6Tsi5wg652E7Jug64uk' # update: old server still holds port
    upd_dry = 'KyB7MH0gLT4gezB9LnByZXYsIHsxfSAtPiB7MH0sIO2bhSDri6Tsi5wg65Ox66GdLCDsnpHsl4Ug64uk7IucIOyLnOyekSwgezJ97LSIIOyViOyXkCB7M30g7ZmV7J24KOyVhOuLiOuptCDrkJjrj4zrprwp' # dry-run update
    upd_ok = '7JeF642w7J207Yq4IOyZhOujjDogezB9' # update done
    upd_rb = '7IOIIOyEnOuyhCh7MH0p6rCAIHsxfey0iCDslYjsl5Ag64u17ZWY7KeAIOyViuyVhCDsnbTsoIQg7ISc67KEKHsyfSnroZwg65CY64+M66aw64ukLg==' # update rolling back
    upd_rb_reason = '7IOIIOyEnOuyhOqwgCB7MH3stIgg7JWI7JeQIC9hcGkvaGVhbHRo7JeQIHsxfeuhnCDri7XtlZjsp4Ag7JWK7JWY64uk' # rollback reason
    upd_rb_ok = '7J207KCEIOyEnOuyhOuhnCDrkJjrj4zroLjri6QoezB9KS4=' # rolled back
    upd_rb_fail = '6rK96rOgOiDrkJjrj4zrprAg7ISc67KE64+EIOuLte2VmOyngCDslYrripTri6QuIOuhnOq3uOulvCDtmZXsnbjtlbTrnbw6IHswfQ==' # rolled back server silent
    upd_rb_copy = '6rK96rOgOiDsnbTsoIQg7ISc67KEIO2MjOydvOydhCDrkJjrj4zrpqzsp4Ag66q77ZaI64ukLiDsp4HsoJEg67O17IKs7ZW06528OiB7MH0gLT4gezF9' # rollback copy failed
    upd_status_fail = '6rK96rOgOiDsl4XrjbDsnbTtirgg6rKw6rO866W8IOuCqOq4sOyngCDrqrvtlojri6Q6IHswfQ==' # status write failed
    upd_nohooks = 'KO2bhSDrk7HroZ0g6rG064SI65yAKQ==' # update: hooks skipped
    upd_run_fail = '6rK96rOgOiDsnpHsl4XsnYQg64uk7IucIOyLnOyeke2VmOyngCDrqrvtlojri6QoezB9KS4=' # update: task restart failed
    task_bad = 'U0hFTFRJRV9UQVNL64qUIOyYgeusuMK37Iir7J6Qwrfqs7XrsLHCt+ygkMK367CR7KSEwrftlZjsnbTtlIjrp4w6IHswfQ==' # bad SHELTIE_TASK
    src_manifest_fail = '66a066as7IqkIG1hbmlmZXN0Lmpzb27snYQg67Cb7KeAIOuqu+2WiOuLpDogezB9' # release manifest download failed
    src_hash = '67Cb7J2AIOyEnOuyhCDtjIzsnbzsnbQg66a066as7IqkIG1hbmlmZXN0Lmpzb27snZgg7ZW07Iuc7JmAIOuLpOultOuLpDogezB9' # server file hash differs from release manifest
    upd_task_fail = '6rK96rOgOiDsnpHsl4Ug7KCV7J2Y66W8IOuwlOq+uOyngCDrqrvtlojri6QoezB9KS4g6rSA66as7J6QIOq2jO2VnOycvOuhnCDshKTsuZjtlZwg7J6R7JeF7J28IOyImCDsnojri6QuIOyEpOy5mOq4sOulvCDsnbzrsJggUG93ZXJTaGVsbOyXkOyEnCDtlZwg67KIIOuLpOyLnCDsi6TtlontlZjrqbQg67CU64CQ64ukLg==' # task XML not changed (admin-created task)
    upd_err = '7JeF642w7J207Yq4IOykkSDsmKTrpZg6IHswfQ==' # error during update
    web_none = 'KOybuSDtmZTrqbQg7YyM7J28IOyXhuydjDogezB9KQ==' # no web files next to the server file
    dry_web = 'KyDsm7kg7ZmU66m0IO2MjOydvCB7MH0gLT4gezF9' # dry-run web files
    web_fail = '6rK96rOgOiDsm7kg7ZmU66m0IO2MjOydvOydhCDrkZDsp4Ag66q77ZaI64ukLiDshJzrsoTripQg6re464yA66GcIOyEpOy5mO2VnOuLpCjsm7kg7ZmU66m07J2AIOuLpOydjCDsl4XrjbDsnbTtirgg65WMIOyxhOybjOynhOuLpCku' # web files failed on install
    web_fallback = 'UEMg7Ju5IO2ZlOuptDogaHR0cDovL2xvY2FsaG9zdDp7MH0v' # web address fallback
    upd_web_nodir = '67Cb7J2AIOybuSDtmZTrqbQg7YyM7J28IO2PtOuNlOqwgCDsl4bri6Q6IHswfQ==' # update: SHELTIE_WEB folder missing
    upd_web_place = '7Ju5IO2ZlOuptCDtjIzsnbzsnYQg65GQ7KeAIOuqu+2WiOuLpDogezB9' # update: could not place web files
    upd_web_skip = '6rK96rOgOiDsm7kg7ZmU66m0IO2MjOydvOydhCDrsJvsp4Ag66q77ZW0IOydtOyghOuMgOuhnCDrkZTri6Qo7ISc67KEIOyXheuNsOydtO2KuOuKlCDqs4Tsho0pLg==' # update: web download failed, kept
    upd_web_rb = '6rK96rOgOiDsnbTsoIQg7Ju5IO2ZlOuptCDtjIzsnbzsnYQg65CY64+M66as7KeAIOuqu+2WiOuLpDogezB9' # update: web rollback failed
    help7 = 'ICAtTm9BdXRvVXBkYXRlOiDshJzrsoQg7J6Q64+ZIOyXheuNsOydtO2KuOulvCDrgYjri6Qo7ISk7KCVIGF1dG9fdXBkYXRlOiBmYWxzZSwg64uk7IucIOyEpOy5mO2VtOuPhCDqt7jrjIDroZwpLiAtVXBkYXRl64qUIOyekOuPmSDsl4XrjbDsnbTtirjqsIAg67aA66W464ukKOyCrOuejOydtCDsk7Dsp4Ag7JWK64qU64ukKS4=' # help line 7
    wrap_ask = 'Y2xhdWRl66W8IFNoZWx0aWXroZwg6rCQ7IyA6rmM7JqUPyDtj7Dsl5DshJwg6riAIOuztOuCtOq4sMK37ZmU66m0IOuztOq4sOq5jOyngCDrkKnri4jri6QgW1kvbl0g' # wrap_ask
    wrap_added = 'ezB9IOyXkCBjbGF1ZGUg7ZWo7IiY66W8IOuEo+yXiOuLpC4=' # wrap_added
    wrap_removed = 'ezB9IOyXkOyEnCBjbGF1ZGUg7ZWo7IiY66W8IOyngOyboOuLpC4=' # wrap_removed
    wrap_dry_add = 'KyB7MH0g7JeQIGNsYXVkZSDtlajsiJgg67iU66GdIOuEo+q4sA==' # wrap_dry_add
    wrap_dry_rm = 'KyB7MH0g7JeQ7IScIGNsYXVkZSDtlajsiJgg67iU66GdIOyngOyasOq4sA==' # wrap_dry_rm
    wrap_link = 'ezB9IOuKlCDsi6zrs7zrpq0g66eB7YGs6528IOqxtOuTnOumrOyngCDslYrslZjri6QuIGNsYXVkZSDtlajsiJjripQg7KeB7KCRIOuEo+yWtOudvCjrgrTsmqnsnYAgaW5zdGFsbC5wczHsnZggV1JBUF9CTE9DSyku' # wrap_link
    wrap_noend = '6rK96rOgOiB7MH0g7JeQIOyLnOyekSDtkZzsi5zrp4wg7J6I6rOgIOuBnSDtkZzsi5zqsIAg7JeG7Ja0IOqxtOuTnOumrOyngCDslYrslZjri6Qu' # wrap_noend
    wrap_fail = '6rK96rOgOiB7MH0g66W8IOqzoOy5mOyngCDrqrvtlojri6QoezF9KS4g7ISk7LmY64qUIOqzhOyGje2VnOuLpC4=' # wrap_fail
    wrap_cfg_fail = '6rK96rOgOiDshKTsoJXsl5Agd3JhcF9jbGF1ZGXrpbwg64Ko6riw7KeAIOuqu+2WiOuLpCh7MH0pLg==' # wrap_cfg_fail
    wrap_done = 'Y2xhdWRlIO2VqOyImOuKlCDsg4ggUG93ZXJTaGVsbCDssL3rtoDthLAg7KCB7Jqp65Cc64ukKOyngOq4iCDssL3snYAgLiAkUFJPRklMRSkuIOybkOuemCBjbGF1ZGXroZwg652E7Jqw66Ck66m0ICRlbnY6U0hFTFRJRV9OT19XUkFQPTEg7ISk7KCVIO2bhCDsi6TtlontlZjqsbDrgpggJiAoR2V0LUNvbW1hbmQgY2xhdWRlIC1Db21tYW5kVHlwZSBBcHBsaWNhdGlvbiku' # wrap_done
    help8 = 'ICAtTm9XcmFwQ2xhdWRlOiBQb3dlclNoZWxsIO2UhOuhnO2VhOyXkCBjbGF1ZGXrpbwgc2hlbHRpZSBydW4gY2xhdWRl66GcIOqwkOyLuOuKlCDtlajsiJjrpbwg64Sj7KeAIOyViuuKlOuLpCjshKTsoJUgd3JhcF9jbGF1ZGU6IGZhbHNlLCDri6Tsi5wg7ISk7LmY7ZW064+EIOq3uOuMgOuhnCkuIO2ZmOqyveuzgOyImCBTSEVMVElFX05PX1dSQVBfQ0xBVURFPTEuIOq4sOuzuOydgCDthLDrr7jrhJDsl5DshJwg66y76rOgIOuEo+uKlOuLpC4=' # help8
    wrap_policy = 'ezB9OiBQb3dlclNoZWxsIOyLpO2WiSDsoJXssYXsnbQgezF96528IOydtCDtlITroZztlYTsnYQg7J297KeAIOuqu+2VtCBjbGF1ZGUg7ZWo7IiY66W8IOuEo+yngCDslYrripTri6Qo7J6I642YIOu4lOuhneydgCDsp4DsmrTri6QpLiDsvJzroKTrqbQgU2V0LUV4ZWN1dGlvblBvbGljeSAtU2NvcGUgQ3VycmVudFVzZXIgUmVtb3RlU2lnbmVkIOulvCDsi6TtlontlZwg65KkIOyEpOy5mOq4sOulvCDri6Tsi5wg64+M66Ck6528Lg==' # wrap_policy
    next_scan = '7Y+w7J2YIFNoZWx0aWUg7JWx7JeQ7IScIOychCBRUuydhCDsiqTsupTtlZjrqbQg7Jew6rKw65Cc64ukLg==' # next: scan the QR
  }
  # messages end
  # English table for the same keys (plain ASCII). T picks it unless the UI language is Korean.
  # messages-en begin
  $MSG_EN = @{
    next_scan = 'Next: open the Sheltie app on your phone and scan the QR code above.'
    help1 = 'Sheltie installer (Windows). Usage: powershell -File install.ps1 [-DryRun] [-Uninstall] [-Help]'
    help2 = '  When run through iex you cannot pass arguments: set SHELTIE_UNINSTALL=1 to uninstall.'
    help3 = '  Environment variables: SHELTIE_SRC, SHELTIE_HC, SHELTIE_PORT (default 8790), SHELTIE_PYTHON,'
    help4 = '  SHELTIE_TAILSCALE, SHELTIE_SKIP_TAILSCALE=1, SHELTIE_HEALTH_TRIES (default 10), SHELTIE_LANG=en|ko'
    unknown_opt = 'Unknown option: {0} (-DryRun, -Uninstall)'
    port_nan = 'SHELTIE_PORT must be a number: {0}'
    port_range = 'Port must be between 1 and 65535: {0}'
    no_task = '(no registered task)'
    serve_off_fail = 'tailscale serve could not be turned off (it may already be off)'
    dry_delete = '+ delete {0} {1}'
    uninstalled = 'Uninstalled. Config and token were kept: {0} (delete it yourself to remove them)'
    win_only = 'This installer only runs on Windows.'
    no_python = 'python not found. Install Python 3.9 or newer from https://www.python.org/downloads/ and run this again (turn on "Add python.exe to PATH" in the installer). If it is somewhere else, set SHELTIE_PYTHON=<path>.'
    old_python = 'python is older than 3.9 ({0}). Install a newer version from python.org.'
    no_hc = 'hc (herdr-core) not found. Install herdr-core first: powershell -c "irm https://releases.herdr.dev/core/install.ps1 | iex" (it creates %LOCALAPPDATA%\Programs\herdr-core\hc.exe). If it is somewhere else, set SHELTIE_HC=<path>.'
    no_ts = 'Tailscale was not found. Sheltie needs Tailscale on both this PC and your phone, signed in to the same account on both. Install it from https://tailscale.com/download, sign in, then run this again.'
    ts_logged_out = 'Tailscale is not signed in. Open the Tailscale app and sign in (use the same account as on your phone), then run this again.'
    src_https = 'The server file is only downloaded over https: {0}'
    dry_mkdir = '+ create folder {0}'
    dry_copy = '+ copy {0} -> {1}'
    dl_fail = 'Could not download the server file: {0}'
    src_missing = 'Server file not found: {0}'
    src_empty = 'The downloaded server file is empty: {0}'
    src_badpy = 'The downloaded server file is not valid Python: {0}'
    dry_init = '+ {0} {1} init'
    cfg_read = 'Could not read the config file: {0}'
    cfg_write = 'Could not update the config file: {0}'
    dry_xml = '+ write {0} (pythonw={1}, server={2}, log={3})'
    xml_fail = 'Could not create the task XML.'
    create_fail = 'Could not register the task with Task Scheduler. Try it yourself: schtasks /Create /TN "{0}" /XML "{1}" /F'
    run_fail = 'Could not start the task. Try it yourself: schtasks /Run /TN "{0}" (log: {1})'
    funnel1 = 'Tailscale Funnel is on for port {0}. As it is, the server is exposed to the internet.'
    funnel2 = 'Turn Funnel off, then run this again: {0} funnel --https={1} off'
    funnel3 = '(to see the current setting: {0} funnel status)'
    serve_exists = 'tailscale serve is already set up (:{0}).'
    serve_fail = 'tailscale serve failed. In the Tailscale admin console (DNS tab), check that HTTPS certificates are enabled, then try it yourself: {0} serve --bg --https={1} http://127.0.0.1:{1}'
    ts_skipped = '(tailscale skipped)'
    dry_health = '+ GET http://127.0.0.1:{0}/api/health (with token)'
    no_health = 'The server is not responding. Check the log: Get-Content -Tail 30 "{0}"'
    health_ok = 'Server is running (port {0}).'
    dry_pair = '+ {0} {1} pair'
    pair_fail = 'The install finished, but the pair command is missing or failed. Run the installer again with the latest server, or enter the address and token ({0}) in the app by hand.'
    pair_skipped = '(installed without tailscale, so pairing is skipped)'
    no_hc_done1 = 'Installed without herdr-core. Hooks, approvals, answering questions, viewing conversations and starting new Claude Code, Codex, Antigravity, Gemini CLI, Copilot, Cursor, OpenCode, Qwen Code and Grok sessions from your phone still work.'
    no_hc_done2 = 'The live terminal view, key input, sheltie run and Amp sessions need herdr-core: run the installer again with -WithHc (if you installed with irm, set $env:SHELTIE_WITH_HC=''1'' and run the same line).'
    hk_skip = '({0}: {1} not found, hooks skipped)'
    hk_added = '{0}{1} hook added: {2}'
    hk_updated = '{0}{1} hook updated: {2}'
    hk_unchanged = '{0} hook is already registered: {1}'
    hk_removed = '{0}{1} hook removed: {2} (backup {2}.sheltie-bak is kept)'
    hk_absent = '{0}: no Sheltie hook found ({1})'
    hk_broken = 'Warning: {0} is not valid JSON, so it was left alone. Fix it and run this again.'
    hk_fail = 'Warning: could not process the {0} hook ({1}). Continuing the install.'
    hk_nopy = 'python not found, so the agent hooks were left in place. Remove the ''sheltie.py'' hook entries from %USERPROFILE%\.claude\settings.json, %USERPROFILE%\.codex\hooks.json and %USERPROFILE%\.qwen\settings.json, and %USERPROFILE%\.config\opencode\plugins\sheltie.js by hand.'
    hk_off = '(-NoHooks: hook registration skipped)'
    hk_restart = 'Restart any Claude Code, Codex, Qwen Code or OpenCode sessions that are already running, or the hooks will not apply to them.'
    cx_trust_dry = '(dry-run) trust the Sheltie hooks in Codex (codex app-server)'
    cx_trust_fail = 'Warning: could not register trust for the Sheltie hooks in Codex ({0}). Approve them with /hooks in the Codex CLI, or on the hooks screen in the Codex app settings.'
    help5 = '  -NoHooks: skip registering (or removing) hooks for Claude Code, Codex and Qwen Code and the OpenCode plugin. The install continues without hc (official hooks only).'
    port_busy = 'Port {0} is still in use by another program. Stop that program and run this again.'
    old_health = 'The old server is still answering. Waiting for the new server...'
    unexpected = 'Unexpected error: {0}'
    mig_found = 'Found a previous install. Stopping its service and moving it to the new location.'
    mig_keep = 'Warning: {0} already exists, so the old config ({1}) was not moved and is left as it is.'
    mig_dry_mv = '+ move {0} -> {1} (paths inside are updated too)'
    mig_fail = 'Could not move the old config folder: {0} -> {1}. Nothing was deleted. Check the permissions and run this again.'
    mig_fix_fail = 'The config folder was moved but the paths inside could not be updated: {0} (change apns_key_path etc. to {1} by hand)'
    mig_moved = 'Config moved: {0} -> {1}'
    mig_link = '{0} is a symlink. Move the folder it points to into {1}, or create a new {1} symlink, then run this again.'
    mig_hooks_left = 'Warning: hooks still call the old server file ({0}). {1} was not deleted. Run install.ps1 again, or remove the ''{2}'' hook entries from those files.'
    help6 = '  -WithHc: if hc (herdr-core) is missing, download the pinned version, check its hash and install it (env SHELTIE_WITH_HC=1). Off by default (new sessions of agents that use ACP work without it). -NoHc and SHELTIE_NO_HC=1 are old options (accepted only).'
    hc_skip = '(herdr-core auto install skipped)'
    hc_fail = 'Could not install herdr-core automatically ({0}).'
    hc_http = 'herdr-core is only downloaded over https: {0}'
    hc_dry = '+ install herdr-core {0} ({1})'
    hc_installing = 'Installing herdr-core {0} ({1})'
    hc_dl = 'download failed: {0}'
    hc_nofile = 'file not found: {0}'
    hc_sum = 'checksum mismatch: the downloaded file is not the expected one'
    hc_noarch = '(herdr-core auto install skipped: no build for this CPU)'
    hc_nosum = 'no checksum to verify against'
    hc_extract = 'could not extract the archive'
    hc_nocore = 'the downloaded bundle has no herdr-core or is incomplete'
    hc_norun = 'the downloaded herdr-core does not run on this machine'
    hc_copy = 'could not install to {0}'
    hc_mirror = 'Could not download herdr-core from the original address ({0}). Trying the mirror ({1})'
    hc_dry_mirror = '+   if that fails, download from the mirror ({0})'
    hc_nohc = 'hc was still not found after the install'
    cmd_foreign = '{0} already exists and was not made by Sheltie, so it was left alone. The sheltie command was not created.'
    cmd_dry = '+ write {0} (sheltie run <agent>)'
    cmd_fail = 'Could not create the sheltie command: {0}'
    hc_path_added = 'Added {0} to your user PATH. hc is found from the next new terminal.'
    cmd_path_added = 'Added {0} to your user PATH. Open a new terminal to use the sheltie command.'
    cmd_path_dry = '+ add {0} to the user PATH'
    cmd_path_dry_rm = '+ remove {0} from the user PATH'
    upd_start = 'Sheltie server update: {0} -> {1}'
    upd_abort = 'Update stopped: {0}'
    upd_nocfg = 'No config found: {0}'
    upd_noserver = 'No installed server file: {0}'
    upd_nosrc = 'No new server file: {0}'
    upd_badpy = 'The new server file is not valid Python: {0}'
    upd_nover = 'The new server file has no SERVER_VERSION: {0}'
    upd_down = 'The version does not go up ({0} -> {1})'
    upd_token = 'Could not read the token from the config: {0}'
    upd_keep = 'Could not keep the current server: {0}'
    upd_place = 'Could not place the new server file: {0}'
    upd_portbusy = 'The old server did not release port {0}, so it was started again'
    upd_dry = '+ {0} -> {0}.prev, {1} -> {0}, re-register hooks, restart the task, check for {3} within {2}s (roll back if not)'
    upd_ok = 'Update done: {0}'
    upd_rb = 'The new server ({0}) did not answer within {1}s. Rolling back to the previous server ({2}).'
    upd_rb_reason = 'The new server did not answer /api/health with {1} within {0}s'
    upd_rb_ok = 'Rolled back to the previous server ({0}).'
    upd_rb_fail = 'Warning: the restored server does not answer either. Check the log: {0}'
    upd_rb_copy = 'Warning: could not restore the previous server file. Copy it back yourself: {0} -> {1}'
    upd_status_fail = 'Warning: could not write the update result: {0}'
    upd_nohooks = '(hook registration skipped)'
    upd_run_fail = 'Warning: could not restart the task ({0}).'
    task_bad = 'SHELTIE_TASK may contain only letters, digits, spaces, dots, underscores and hyphens: {0}'
    src_manifest_fail = 'Could not download the release manifest.json: {0}'
    src_hash = 'The downloaded server file does not match the hash in the release manifest.json: {0}'
    upd_task_fail = 'Warning: could not change the task definition ({0}). The task may have been installed with admin rights. Run the installer once more from a normal PowerShell to apply it.'
    upd_err = 'Error during update: {0}'
    web_none = '(no web files: {0})'
    dry_web = '+ web files {0} -> {1}'
    web_fail = 'Warning: could not place the web files. The server is installed anyway (the web screen is filled in at the next update).'
    web_fallback = 'PC web screen: http://localhost:{0}/'
    upd_web_nodir = 'The downloaded web files folder is missing: {0}'
    upd_web_place = 'Could not place the web files: {0}'
    upd_web_skip = 'Warning: could not download the web files, so the previous ones stay (the server update continues).'
    upd_web_rb = 'Warning: could not restore the previous web files: {0}'
    help7 = '  -NoAutoUpdate: turn off server auto-update (config auto_update: false, kept on reinstall). -Update is called by auto-update (not for people).'
    wrap_ask = 'Wrap claude with Sheltie? This lets you send text and view the screen from your phone [Y/n]'
    wrap_added = 'Added the claude function to {0}.'
    wrap_removed = 'Removed the claude function from {0}.'
    wrap_dry_add = '+ add the claude function block to {0}'
    wrap_dry_rm = '+ remove the claude function block from {0}'
    wrap_link = '{0} is a symlink, so it was left alone. Add the claude function yourself (its text is WRAP_BLOCK in install.ps1).'
    wrap_noend = 'Warning: {0} has a start marker but no end marker, so it was left alone.'
    wrap_fail = 'Warning: could not update {0} ({1}). Continuing the install.'
    wrap_cfg_fail = 'Warning: could not save wrap_claude in the config ({0}).'
    wrap_done = 'The claude function applies from a new PowerShell window (in this one: . $PROFILE). To start the original claude, set $env:SHELTIE_NO_WRAP=1 first, or run & (Get-Command claude -CommandType Application).'
    help8 = '  -NoWrapClaude: do not add a function to the PowerShell profiles that wraps claude as sheltie run claude (config wrap_claude: false, kept on reinstall). Env SHELTIE_NO_WRAP_CLAUDE=1. By default it asks on a console and adds it.'
    wrap_policy = '{0}: the PowerShell execution policy is {1}, so this profile cannot be read and the claude function is not added (an old block is removed). To enable it, run Set-ExecutionPolicy -Scope CurrentUser RemoteSigned and run the installer again.'
  }
  # messages-en end
  # UI language: SHELTIE_LANG=en|ko forces it, otherwise Korean when (Get-UICulture).Name starts with ko, else English.
  $UILANG = 'en'
  if ($env:SHELTIE_LANG -and ($env:SHELTIE_LANG -match '^(ko|en)')) { $UILANG = $Matches[1].ToLower() }
  else { try { if ((Get-UICulture).Name -like 'ko*') { $UILANG = 'ko' } } catch {} }
  $env:SHELTIE_LANG = $UILANG  # the server (pair, codex-trust) speaks the same language
  function T([string]$Key) {
    # xml_* go into the task definition (compared with deploy/windows-task.xml), so they stay Korean in every language.
    if ($UILANG -eq 'en' -and $MSG_EN.ContainsKey($Key)) { $s = $MSG_EN[$Key] }
    else { $s = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($MSG[$Key])) }
    if ($args.Count -gt 0) { return ($s -f $args) }
    return $s
  }

  # Task XML. The TimeTrigger repeats every minute while the user is logged on: with IgnoreNew it starts the server
  # only when it is not running. RestartOnFailure does not restart a server that exits non-zero (7950: exit 1 and
  # os._exit both stayed down), so this is what brings a crashed server back (and lets the crash guard count starts).
  $TASK_XML_BUILTIN = @'
<?xml version="1.0" encoding="UTF-16"?>
@XML_COMMENT@
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>@XML_DESC@</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>@USER@</UserId>
    </LogonTrigger>
    <TimeTrigger>
      <Repetition>
        <Interval>PT1M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>@USER@</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>@PYTHONW@</Command>
      <Arguments>"@SERVER@" serve</Arguments>
      <WorkingDirectory>@WORKDIR@</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
'@

  # Merge script for Claude Code / Codex / Qwen Code hook files and the OpenCode plugin file. Same text as in install.sh (a test compares them). Needs python.exe, not pythonw.
  $HOOKS_PY = @'
# ---- hooks_merge.py begin (install.sh and install.ps1 embed this identical text; a test compares them)
# usage: hooks_merge.py <install|uninstall> <claude|codex|qwen|opencode|agy> <settings-file> <python-exe> <server-file> <posix|windows> [dry]
# For opencode <settings-file> is the plugin file (plugins/sheltie.js): written or removed whole, only when it carries
# our mark on its first line (another file with that name is left alone: broken).
# For agy <settings-file> is ~/.gemini/config/hooks.json: its top-level keys are hook names (no "hooks" wrapper);
# only the key "sheltie" is written or removed, other names are kept.
# Prints exactly one status word: added | updated | unchanged | removed | absent | broken | error
import json, os, shutil, sys

action, target, path, py, server, flavor = sys.argv[1:7]
dry = len(sys.argv) > 7 and sys.argv[7] == "dry"
MARK = "sheltie.py"
OLD_MARKS = ("herdr_remote.py",)  # previous install path: replaced on install, removed on uninstall


def ours(cmd):
    if not isinstance(cmd, str):
        return False
    for m in (MARK,) + OLD_MARKS:
        i = cmd.find(m)
        if i >= 0 and cmd[i + len(m):].startswith(('" hook ', "' hook ", '" hook-wait ', "' hook-wait ")):
            return True
    return False


def spec():
    # (event, matcher or None, timeout seconds)
    if target == "claude":
        return [("PermissionRequest", "*", 600), ("PreToolUse", "AskUserQuestion|ExitPlanMode", 600),
                ("SessionStart", None, 10), ("SessionEnd", None, 10), ("UserPromptSubmit", None, 10), ("Stop", None, 10),
                # Tool-finished signals: Claude Code keeps the PermissionRequest hook alive after the PC answers,
                # so the server frees the held request when the same tool ends (short timeout, no output).
                ("PostToolUse", "*", 5), ("PostToolUseFailure", "*", 5)]
    if target == "qwen":
        # Qwen Code reads hook timeouts in seconds (default 60): PermissionRequest must outlast the server hold.
        return [("PermissionRequest", "*", 600), ("SessionStart", None, 10), ("SessionEnd", None, 10),
                ("UserPromptSubmit", None, 10), ("Stop", None, 10)]
    return [("PermissionRequest", "*", 600), ("SessionStart", None, 10), ("SessionEnd", None, 3),
            ("UserPromptSubmit", None, 10), ("Stop", None, 10)]


def handler(timeout):
    h = {"type": "command"}
    if flavor == "windows":
        if target in ("claude", "qwen"):
            h["command"] = '& "%s" "%s" hook %s' % (py, server, target)
            h["shell"] = "powershell"
        else:
            # Codex does not document its Windows shell: go through powershell.exe explicitly.
            inner = "& '%s' '%s' hook codex" % (py.replace("'", "''"), server.replace("'", "''"))
            h["command"] = 'powershell.exe -NoProfile -Command "%s"' % inner
    else:
        h["command"] = '"%s" "%s" hook %s' % (py, server, target)
    h["timeout"] = timeout
    return h


def wait_handler():
    # Claude Stop, async: waits for a message sent from the phone; exit 2 + stderr wakes the idle session.
    h = {"type": "command"}
    if flavor == "windows":
        # PowerShell -Command would turn a native exit code 2 into 1: pass it through.
        h["command"] = '& "%s" "%s" hook-wait claude; exit $LASTEXITCODE' % (py, server)
        h["shell"] = "powershell"
    else:
        h["command"] = '"%s" "%s" hook-wait claude' % (py, server)
    h["asyncRewake"] = True
    h["timeout"] = 86400
    return h


def strip(groups):
    """Remove our handlers from an event's group list. Returns (new groups, index where ours was, found)."""
    out, pos, found = [], None, False
    for g in groups:
        hs = g.get("hooks") if isinstance(g, dict) else None
        if not isinstance(hs, list):
            out.append(g)
            continue
        keep = [h for h in hs if not (isinstance(h, dict) and ours(h.get("command")))]
        if len(keep) != len(hs):
            found = True
            if pos is None:
                pos = len(out)
            if keep:
                g = dict(g)
                g["hooks"] = keep
                out.append(g)
        else:
            out.append(g)
    return out, pos, found


PLUGIN_MARK = "// sheltie-opencode-plugin"
PLUGIN = r'''// sheltie-opencode-plugin
// Written by the Sheltie installer and removed by its uninstaller. Hands OpenCode permission prompts and turn
// events to the local Sheltie server ("sheltie.py hook opencode") so they can be answered from the phone.
// Any failure is ignored: the OpenCode dialog stays as it is.
import { spawn, spawnSync } from "child_process"
import os from "os"
import path from "path"

const PY = __SHELTIE_PY__
const SERVER = __SHELTIE_SERVER__
const DB = path.join(process.env.XDG_DATA_HOME || path.join(os.homedir(), ".local", "share"), "opencode", "opencode.db")

export const SheltiePlugin = async (input) => {
  let dir = process.cwd()
  let client = null
  if (input) {
    if (typeof input.directory === "string") dir = input.directory
    client = input.client
  }
  const parents = {}
  const busy = {}
  const ran = {}
  const turns = {}
  const live = {}
  const pending = {}
  // A subagent session asks under its own id: show it as its top session, answer with its own id.
  const root = (sid) => {
    let s = sid
    for (let i = 0; i < 20; i++) {
      if (!parents[s]) break
      s = parents[s]
    }
    return s
  }
  const base = (sid, ev) => {
    const r = root(sid)
    live[r] = true
    return { hook_event_name: ev, session_id: r, cwd: dir, opencode_db: DB }
  }
  const send = (body, done) => {
    try {
      const child = spawn(PY, [SERVER, "hook", "opencode"], { stdio: ["pipe", "pipe", "ignore"], windowsHide: true })
      let out = ""
      child.on("error", () => {})
      child.stdout.on("data", (d) => { out += d })
      child.on("close", () => {
        if (done) {
          try { done(out) } catch (e) {}
        }
      })
      child.stdin.on("error", () => {})
      child.stdin.end(JSON.stringify(body))
      return child
    } catch (e) {
      return null
    }
  }
  // Server answer (Claude hook shape) -> OpenCode reply: allow + updatedPermissions = always, allow = once, deny = reject.
  const answer = async (sid, id, out) => {
    delete pending[id]
    let dec = null
    try { dec = JSON.parse(out).hookSpecificOutput.decision } catch (e) { return }
    if (!dec) return
    let response = null
    if (dec.behavior === "allow") {
      response = "once"
      if (Array.isArray(dec.updatedPermissions)) {
        if (dec.updatedPermissions.length > 0) response = "always"
      }
    } else if (dec.behavior === "deny") {
      response = "reject"
    }
    if (!response) return
    if (!client) return
    try {
      await client.postSessionIdPermissionsPermissionId({ path: { id: sid, permissionID: id }, body: { response: response } })
    } catch (e) {}
  }
  process.on("exit", () => {
    for (const sid of Object.keys(live)) {
      try {
        const body = JSON.stringify({ hook_event_name: "SessionEnd", session_id: sid, cwd: dir, reason: "exit" })
        spawnSync(PY, [SERVER, "hook", "opencode"], { input: body, stdio: ["pipe", "ignore", "ignore"], timeout: 3000, windowsHide: true })
      } catch (e) {}
    }
  })
  return {
    event: async ({ event }) => {
      try {
        if (!event) return
        const p = event.properties || {}
        const sid = p.sessionID
        if (typeof sid !== "string") return
        if (event.type === "session.created") {
          const info = p.info || {}
          if (typeof info.parentID === "string") {
            parents[sid] = info.parentID
            return
          }
          send(base(sid, "SessionStart"))
        } else if (event.type === "session.status") {
          if (parents[sid]) return
          let t = null
          if (p.status) t = p.status.type
          if (t === "busy") {
            if (!busy[sid]) {
              busy[sid] = true
              ran[sid] = true
              send(base(sid, "UserPromptSubmit"))
            }
          } else {
            busy[sid] = false
          }
        } else if (event.type === "session.idle") {
          if (parents[sid]) return
          busy[sid] = false
          if (!ran[sid]) return
          ran[sid] = false
          turns[sid] = (turns[sid] || 0) + 1
          const b = base(sid, "Stop")
          b.turn_id = sid + "#" + turns[sid]
          send(b)
        } else if (event.type === "permission.asked") {
          const id = p.id
          if (typeof id !== "string") return
          const b = base(sid, "PermissionRequest")
          b.tool_name = "tool"
          if (typeof p.permission === "string") b.tool_name = p.permission
          let meta = {}
          if (p.metadata) {
            if (typeof p.metadata === "object") meta = p.metadata
          }
          let pats = []
          if (Array.isArray(p.patterns)) pats = p.patterns
          b.tool_input = { patterns: pats, metadata: meta }
          b.always = []
          if (Array.isArray(p.always)) b.always = p.always.filter((x) => typeof x === "string")
          b.request_id = id
          const child = send(b, (out) => answer(sid, id, out))
          if (child) pending[id] = child
        } else if (event.type === "permission.replied") {
          // Answered on the PC (or by us): drop the held request so the server sees the hook go away.
          const c = pending[p.requestID]
          if (c) {
            delete pending[p.requestID]
            try { c.kill() } catch (e) {}
          }
        }
      } catch (e) {}
    },
  }
}
'''


def plugin_main():
    existed = os.path.exists(path)
    cur = None
    if existed:
        try:
            with open(path, encoding="utf-8") as f:
                cur = f.read()
        except (ValueError, OSError):
            return "broken"
        if not cur.startswith(PLUGIN_MARK):
            return "broken"
    if action == "uninstall":
        if not existed:
            return "absent"
        if not dry:
            os.remove(path)
        return "removed"
    text = PLUGIN.replace("__SHELTIE_PY__", json.dumps(py)).replace("__SHELTIE_SERVER__", json.dumps(server))
    if cur == text:
        return "unchanged"
    if not dry:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".sheltie-tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    return "updated" if existed else "added"


AGY_NAME = "sheltie"


def agy_entry():
    def h(timeout):
        if flavor == "windows":
            inner = "& '%s' '%s' hook agy" % (py.replace("'", "''"), server.replace("'", "''"))
            cmd = 'powershell.exe -NoProfile -Command "%s"' % inner
        else:
            cmd = '"%s" "%s" hook agy' % (py, server)
        return {"type": "command", "command": cmd, "timeout": timeout}
    # No PreToolUse: agy has no "only when it would ask" event, so holding every run/write would stall agy on the PC
    # until the phone answers. Approval stays in agy's own flow (the server still handles PreToolUse if added by hand).
    return {"SessionStart": [h(10)], "PreInvocation": [h(10)], "Stop": [h(10)]}


def agy_ours(entry):
    if not isinstance(entry, dict):
        return False
    for groups in entry.values():
        for g in groups if isinstance(groups, list) else []:
            hs = g.get("hooks") if isinstance(g, dict) and isinstance(g.get("hooks"), list) else [g]
            if any(isinstance(h, dict) and ours(h.get("command")) for h in hs):
                return True
    return False


def agy_main():
    doc = {}
    existed = os.path.exists(path)
    if existed:
        try:
            with open(path, encoding="utf-8-sig") as f:
                text = f.read()
            doc = json.loads(text) if text.strip() else {}
        except (ValueError, OSError):
            return "broken"
        if not isinstance(doc, dict):
            return "broken"
    elif action == "uninstall":
        return "absent"
    cur = doc.get(AGY_NAME)
    if cur is not None and not agy_ours(cur):
        return "error" if action == "install" else "absent"  # a hook of that name that is not ours: leave it alone
    if action == "install":
        new = agy_entry()
        if cur == new:
            return "unchanged"
        doc[AGY_NAME] = new
    else:
        if cur is None:
            return "absent"
        del doc[AGY_NAME]
    if not dry:
        if action == "uninstall" and not doc:
            os.remove(path)
            return "removed"
        if existed and not os.path.exists(path + ".sheltie-bak"):
            shutil.copy2(path, path + ".sheltie-bak")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".sheltie-tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(doc, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    if action == "uninstall":
        return "removed"
    return "updated" if cur is not None else "added"


def main():
    if target == "opencode":
        return plugin_main()
    if target == "agy":
        return agy_main()
    doc = {}
    existed = os.path.exists(path)
    if existed:
        try:
            with open(path, encoding="utf-8-sig") as f:
                text = f.read()
            doc = json.loads(text) if text.strip() else {}
        except (ValueError, OSError):
            return "broken"
        if not isinstance(doc, dict):
            return "broken"
    elif action == "uninstall":
        return "absent"
    before = json.dumps(doc, sort_keys=True)
    hooks = doc.get("hooks")
    if hooks is None:
        hooks = {}
    if not isinstance(hooks, dict) or any(not isinstance(v, list) for v in hooks.values()):
        return "broken"
    had = False
    if action == "install":
        for ev, matcher, timeout in spec():
            groups, pos, found = strip(hooks.get(ev, []))
            had = had or found
            grp = {}
            if matcher is not None:
                grp["matcher"] = matcher
            grp["hooks"] = [handler(timeout)]
            if target == "claude" and ev == "Stop":
                grp["hooks"].append(wait_handler())
            groups.insert(len(groups) if pos is None else pos, grp)
            hooks[ev] = groups
        doc["hooks"] = hooks
    else:
        for ev in list(hooks):
            groups, pos, found = strip(hooks[ev])
            had = had or found
            if groups:
                hooks[ev] = groups
            else:
                del hooks[ev]
        if not had:
            return "absent"
        if hooks:
            doc["hooks"] = hooks
        else:
            doc.pop("hooks", None)
    if json.dumps(doc, sort_keys=True) == before and existed:
        return "unchanged"
    if not dry:
        if existed and not os.path.exists(path + ".sheltie-bak"):
            shutil.copy2(path, path + ".sheltie-bak")
        tmp = path + ".sheltie-tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(doc, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    if action == "uninstall":
        return "removed"
    return "updated" if had else "added"


try:
    print(main())
except Exception:
    print("error")
# ---- hooks_merge.py end
'@

  $HELP_TEXT = @((T 'help1'), (T 'help2'), (T 'help3'), (T 'help4'), (T 'help5'), (T 'help6'), (T 'help7'), (T 'help8'))

  function Say([string]$Msg) { Write-Host $Msg }
  function Die([int]$Code, [string]$Msg) {
    [Console]::Error.WriteLine($Msg)
    $global:HRCode = $Code
    throw 'HRExit'
  }
  # Mutating commands run only through here. With dry-run it just prints.
  # Drop native stderr lines merged with 2>&1 (see Run).
  filter NoErr { if ($_ -isnot [System.Management.Automation.ErrorRecord]) { $_ } }
  function Run([string]$Exe, [string[]]$A, [switch]$Quiet) {
    if ($DRY) { Say ('+ ' + ((@($Exe) + $A) -join ' ')); return 0 }
    # 2>&1 | Out-Null, not 2>$null: PS5.1 still writes 2>$null native stderr to a transcript (7950 measured).
    if ($Quiet) { & $Exe @A 2>&1 | Out-Null } else { & $Exe @A | Out-Host }
    return $LASTEXITCODE
  }
  # Add/remove our hook entries in ~/.claude/settings.json, ~/.codex/hooks.json, ~/.qwen/settings.json and write/remove
  # ~/.config/opencode/plugins/sheltie.js (only agents whose folder exists).
  function Apply-Hooks([string]$Act, [string]$Py) {
    $script = Join-Path ([IO.Path]::GetTempPath()) ('hooks_merge.' + [guid]::NewGuid().ToString('N').Substring(0, 8) + '.py')
    [IO.File]::WriteAllText($script, $HOOKS_PY, (New-Object System.Text.UTF8Encoding($false)))
    $pre = ''
    if ($DRY) { $pre = '(dry-run) ' }
    $cxHooks = $false
    try {
      foreach ($agent in @('claude', 'codex', 'qwen', 'opencode', 'agy')) {
        $dir = Join-Path $env:USERPROFILE ".$agent"
        $name = 'settings.json'
        if ($agent -eq 'codex') { $name = 'hooks.json' }
        if ($agent -eq 'opencode') {
          $dir = Join-Path $env:USERPROFILE '.config\opencode'
          $name = 'plugins\sheltie.js'
        }
        if ($agent -eq 'agy') {
          $dir = Join-Path $env:USERPROFILE '.gemini'
          $name = 'config\hooks.json'
        }
        $file = Join-Path $dir $name
        # agy creates ~/.gemini on first run: register anyway when agy itself is installed (install order does not matter).
        $agyBin = ($agent -eq 'agy') -and ($Act -eq 'install') -and ((Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe')) -or [bool](Get-Command agy -ErrorAction SilentlyContinue))
        if (-not $agyBin -and -not (Test-Path -LiteralPath $dir -PathType Container)) { Say (T 'hk_skip' $agent $dir); continue }
        $pa = @($script, $Act, $agent, $file, $Py, $SERVER, 'windows')
        if ($DRY) { $pa += 'dry' }
        $res = 'error'
        try { $res = "$(& $Py @pa 2>&1 | NoErr | Select-Object -First 1)".Trim() } catch { $res = 'error' }
        switch ($res) {
          'added' { Say (T 'hk_added' $pre $agent $file) }
          'updated' { Say (T 'hk_updated' $pre $agent $file) }
          'unchanged' { Say (T 'hk_unchanged' $agent $file) }
          'removed' { Say (T 'hk_removed' $pre $agent $file) }
          'absent' { Say (T 'hk_absent' $agent $file) }
          'broken' { [Console]::Error.WriteLine((T 'hk_broken' $file)) }
          default { [Console]::Error.WriteLine((T 'hk_fail' $agent $file)) }
        }
        if ($agent -eq 'codex' -and $Act -eq 'install' -and @('added', 'updated', 'unchanged') -contains $res) { $cxHooks = $true }
      }
    } finally {
      Remove-Item -LiteralPath $script -Force -ErrorAction SilentlyContinue
    }
    if ($cxHooks) { Codex-Trust $Py }
  }
  # Codex runs only hooks whose trust is recorded in config.toml. Installing = consent: the server's codex-trust asks
  # `codex app-server` and records trust for our hooks only (others untouched). Failure only warns.
  function Codex-Trust([string]$Py) {
    if ($DRY) { Say (T 'cx_trust_dry'); return }
    $ErrorActionPreference = 'Continue'  # function scope: native stderr lines must not throw
    $oldUtf8 = $env:PYTHONUTF8
    $env:PYTHONUTF8 = '1'
    $lines = @()
    $rc = 1
    try {
      $lines = @(& $Py $SERVER 'codex-trust' 2>&1 | ForEach-Object { "$_" })
      $rc = $LASTEXITCODE
    } catch {
      $lines = @("$($_.Exception.Message)")
      $rc = 1
    } finally {
      $env:PYTHONUTF8 = $oldUtf8
    }
    $last = "$(@($lines | Where-Object { "$_".Trim() }) | Select-Object -Last 1)".Trim()
    if ($rc -eq 0) {
      if ($last) { Say $last }
    } else {
      [Console]::Error.WriteLine((T 'cx_trust_fail' $last))
    }
  }
  function Read-Config([string]$Path = $CONFIG) {
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    try { return ([IO.File]::ReadAllText($Path) | ConvertFrom-Json) } catch { return $null }
  }
  function Config-Port {
    # The new config, or the previous install's config if there is no new one yet.
    $c = Read-Config
    if (-not $c) { $c = Read-Config (Join-Path $OLD_CONFIG_DIR 'config.json') }
    if ($c -and $c.port) { return [int]$c.port }
    return 8790
  }
  function Find-Python {
    $over = $env:SHELTIE_PYTHON
    if ($over) {
      if (Test-Path -LiteralPath $over -PathType Leaf) { return $over }
      return $null
    }
    $py = Get-Command py -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($py) {
      $out = & $py.Source -3 -c 'import sys; print(sys.executable)' 2>&1 | NoErr
      $exe = "$($out | Select-Object -First 1)".Trim()  # empty output (py launcher but no Python) must not throw
      if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path -LiteralPath $exe -PathType Leaf)) { return $exe }
    }
    foreach ($c in @(Get-Command python -CommandType Application -All -ErrorAction SilentlyContinue)) {
      if ($c.Source -notlike '*\WindowsApps\*') { return $c.Source }
    }
    return $null
  }
  function Task-Python {
    # python.exe of the registered task (its <Command> is pythonw.exe): -Update keeps the interpreter the service uses.
    try {
      $x = [xml][IO.File]::ReadAllText($TASK_COPY)
      $c = [string]$x.Task.Actions.Exec.Command
    } catch { return $null }
    if (-not $c -or -not (Test-Path -LiteralPath $c -PathType Leaf)) { return $null }
    $p = Join-Path (Split-Path -Parent $c) 'python.exe'
    if (Test-Path -LiteralPath $p -PathType Leaf) { return $p }
    return $c
  }
  function Find-Tailscale {
    $over = $env:SHELTIE_TAILSCALE
    if ($over) {
      if (Test-Path -LiteralPath $over -PathType Leaf) { return $over }
      return $null
    }
    $t = Get-Command tailscale -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($t) { return $t.Source }
    $p = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
    if (Test-Path -LiteralPath $p -PathType Leaf) { return $p }
    return $null
  }
  function Find-Hc {
    $over = $env:SHELTIE_HC
    if ($over) {
      if (Test-Path -LiteralPath $over -PathType Leaf) { return $over }
      return $null
    }
    $p = Join-Path $LOCAL 'Programs\herdr-core\hc.exe'
    if (Test-Path -LiteralPath $p -PathType Leaf) { return $p }
    $h = Get-Command hc -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($h) { return $h.Source }
    $c = Join-Path $LOCAL 'Programs\herdr-core\herdr-core.exe'
    if (Test-Path -LiteralPath $c -PathType Leaf) { return $c }
    return $null
  }
  function Install-Hc {
    # -WithHc only: download the pinned herdr-core zip, check its SHA256 and install it. Never throws: returns the hc path or $null.
    if (-not $WITHHC) { return $null }  # default: herdr-core is optional and not downloaded
    if ($NOHC) { Say (T 'hc_skip'); return $null }
    $src = $env:SHELTIE_HC_URL
    $mirror = $null
    if (-not $src) {
      $arch = $env:PROCESSOR_ARCHITEW6432
      if (-not $arch) { $arch = $env:PROCESSOR_ARCHITECTURE }
      if ($arch -ne 'AMD64') { Say (T 'hc_noarch'); return $null }
      $src = "$HC_BASE_URL/herdr-core-windows-x86_64.zip"
      $mirror = "$HC_MIRROR_URL/herdr-core-windows-x86_64.zip"
    }
    $want = $env:SHELTIE_HC_SHA256
    if (-not $want) { $want = $HC_SHA_WIN }
    if ($src -like 'http://*') { Say (T 'hc_fail' (T 'hc_http' $src)); return $null }
    if ($DRY) {
      Say (T 'hc_dry' $HC_PIN_VERSION $src)
      if ($mirror) { Say (T 'hc_dry_mirror' $mirror) }
      return $null
    }
    if (-not $want) { Say (T 'hc_fail' (T 'hc_nosum')); return $null }
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ('sheltie-hc.' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    try {
      New-Item -ItemType Directory -Force -Path $tmp | Out-Null
      $zip = Join-Path $tmp 'hc.zip'
      Say (T 'hc_installing' $HC_PIN_VERSION $src)
      # Download $from into $zip and check its hash. Returns $null on success, else the failure reason.
      $fetch = {
        param([string]$from)
        Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
        if ($from -like 'https://*') {
          try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
          } catch {}
          try { Invoke-WebRequest -UseBasicParsing -Uri $from -OutFile $zip } catch { return (T 'hc_dl' $from) }
        } else {
          if (-not (Test-Path -LiteralPath $from -PathType Leaf)) { return (T 'hc_nofile' $from) }
          Copy-Item -LiteralPath $from -Destination $zip -Force
        }
        # .NET, not Get-FileHash: that one fails when PowerShell 7 starts 5.1.
        $stream = [IO.File]::OpenRead($zip)
        try { $got = -join ([Security.Cryptography.SHA256]::Create().ComputeHash($stream) | ForEach-Object { $_.ToString('x2') }) } finally { $stream.Close() }
        if ($got -ne $want.Trim().ToLowerInvariant()) { return (T 'hc_sum') }
        return $null
      }
      $why = & $fetch $src
      if ($why -and $mirror) {
        Say (T 'hc_mirror' $why $mirror)
        $why = & $fetch $mirror
      }
      if ($why) { Say (T 'hc_fail' $why); return $null }
      # Windows' own tar opens zips; Git Bash's, often first on PATH, cannot.
      $tar = Join-Path $env:SystemRoot 'System32\tar.exe'
      $x = Join-Path $tmp 'x'
      New-Item -ItemType Directory -Force -Path $x | Out-Null
      if (-not (Test-Path -LiteralPath $tar -PathType Leaf)) { Say (T 'hc_fail' (T 'hc_extract')); return $null }
      & $tar -xf $zip -C $x
      if ($LASTEXITCODE -ne 0) { Say (T 'hc_fail' (T 'hc_extract')); return $null }
      $new = Join-Path $x 'herdr-core.exe'
      if (-not (Test-Path -LiteralPath $new -PathType Leaf) -or -not (Test-Path -LiteralPath (Join-Path $x 'conpty\conpty.dll') -PathType Leaf)) {
        Say (T 'hc_fail' (T 'hc_nocore')); return $null
      }
      $runs = $false
      try { & $new --version *> $null; $runs = ($LASTEXITCODE -eq 0) } catch { $runs = $false }
      if (-not $runs) { Say (T 'hc_fail' (T 'hc_norun')); return $null }
      $dir = Join-Path $LOCAL 'Programs\herdr-core'
      $exe = Join-Path $dir 'herdr-core.exe'
      try {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        Copy-Item -LiteralPath $new -Destination $exe -Force
        Copy-Item -LiteralPath (Join-Path $x 'conpty') -Destination $dir -Recurse -Force
        $notices = Join-Path $x 'THIRD-PARTY-NOTICES'
        if (Test-Path -LiteralPath $notices) { Copy-Item -LiteralPath $notices -Destination $dir -Recurse -Force }
      } catch { Say (T 'hc_fail' (T 'hc_copy' $dir)); return $null }
      $hcExe = Join-Path $dir 'hc.exe'
      if (-not (Get-Command hc -CommandType Application -ErrorAction SilentlyContinue) -and -not (Test-Path -LiteralPath $hcExe)) {
        try { New-Item -ItemType HardLink -Path $hcExe -Target $exe | Out-Null } catch { Say (T 'hc_fail' $_.Exception.Message) }
      }
      try { if (Add-UserPath $dir) { Say (T 'hc_path_added' $dir) } } catch { Say (T 'hc_fail' $_.Exception.Message) }
    } catch {
      Say (T 'hc_fail' $_.Exception.Message)
      return $null
    } finally {
      Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
    $h = Find-Hc
    if (-not $h) { Say (T 'hc_fail' (T 'hc_nohc')); return $null }
    return $h
  }
  # ---- sheltie command: %LOCALAPPDATA%\sheltie\bin\sheltie.cmd on the user PATH
  function Norm-PathEntry([string]$E) {
    return [Environment]::ExpandEnvironmentVariables($E.Trim()).TrimEnd('\').ToLowerInvariant()
  }
  function Get-UserPathRaw {
    # Returns @{ Value; Kind } with variables left unexpanded; Value is $null when there is no Path value yet.
    $r = @{ Value = $null; Kind = 'ExpandString' }
    $k = $null
    try { $k = Get-Item -LiteralPath $ENVKEY -ErrorAction Stop } catch { return $r }
    $names = @($k.GetValueNames())
    if ($names -contains 'Path') {
      $r.Value = [string]$k.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
      $r.Kind = [string]$k.GetValueKind('Path')
    }
    return $r
  }
  function Set-UserPathRaw([string]$Value, [string]$Kind) {
    if (-not (Test-Path -LiteralPath $ENVKEY)) { New-Item -Path $ENVKEY -Force | Out-Null }
    if ($Kind -ne 'String') { $Kind = 'ExpandString' }
    New-ItemProperty -LiteralPath $ENVKEY -Name 'Path' -Value $Value -PropertyType $Kind -Force | Out-Null
    if (-not $env:SHELTIE_ENV_KEY) {
      # Tell running programs (Explorer) the environment changed so new terminals pick it up.
      try {
        Add-Type -Namespace Sheltie -Name Win -MemberDefinition '[System.Runtime.InteropServices.DllImport("user32.dll", SetLastError = true, CharSet = System.Runtime.InteropServices.CharSet.Auto)] public static extern System.IntPtr SendMessageTimeout(System.IntPtr hWnd, uint Msg, System.UIntPtr wParam, string lParam, uint fuFlags, uint uTimeout, out System.UIntPtr lpdwResult);'
        $res = [UIntPtr]::Zero
        [void][Sheltie.Win]::SendMessageTimeout([IntPtr]0xffff, 0x1A, [UIntPtr]::Zero, 'Environment', 2, 3000, [ref]$res)
      } catch {}
    }
  }
  function Add-UserPath([string]$Dir) {
    $cur = Get-UserPathRaw
    $want = Norm-PathEntry $Dir
    $parts = @()
    if ($cur.Value) { $parts = @($cur.Value.Split(';') | Where-Object { $_.Trim() -ne '' }) }
    foreach ($e in $parts) { if ((Norm-PathEntry $e) -eq $want) { return $false } }
    Set-UserPathRaw (($parts + $Dir) -join ';') $cur.Kind
    return $true
  }
  function Remove-UserPath([string]$Dir) {
    $cur = Get-UserPathRaw
    if (-not $cur.Value) { return $false }
    $want = Norm-PathEntry $Dir
    $parts = @($cur.Value.Split(';') | Where-Object { $_.Trim() -ne '' })
    $keep = @($parts | Where-Object { (Norm-PathEntry $_) -ne $want })
    if ($keep.Count -eq $parts.Count) { return $false }
    Set-UserPathRaw ($keep -join ';') $cur.Kind
    return $true
  }
  function Test-OurCmd {
    if (-not (Test-Path -LiteralPath $CMD_PATH -PathType Leaf)) { return $false }
    try { return ([IO.File]::ReadAllText($CMD_PATH).Contains($CMD_MARK)) } catch { return $false }
  }
  function Install-Command {
    if ((Test-Path -LiteralPath $CMD_PATH) -and -not (Test-OurCmd)) { Say (T 'cmd_foreign' $CMD_PATH); return }
    if ($DRY) { Say (T 'cmd_dry' $CMD_PATH); Say (T 'cmd_path_dry' $CMD_DIR); return }
    try {
      New-Item -ItemType Directory -Force -Path $CMD_DIR | Out-Null
      $body = "@echo off`r`n${CMD_MARK}: created by the Sheltie installer, removed on uninstall`r`n`"$PY`" `"$SERVER`" %*`r`nexit /b %ERRORLEVEL%`r`n"
      $enc = [Text.Encoding]::GetEncoding([Globalization.CultureInfo]::CurrentCulture.TextInfo.OEMCodePage)
      $tmpc = "$CMD_PATH.tmp"
      [IO.File]::WriteAllText($tmpc, $body, $enc)
      Move-Item -LiteralPath $tmpc -Destination $CMD_PATH -Force
      if (Add-UserPath $CMD_DIR) { Say (T 'cmd_path_added' $CMD_DIR) }
    } catch {
      Say (T 'cmd_fail' $_.Exception.Message)
    }
  }
  function Uninstall-Command {
    # Remove only our own sheltie.cmd; drop the PATH entry and folder only when nothing else lives there.
    $ours = Test-OurCmd
    $foreign = (Test-Path -LiteralPath $CMD_PATH) -and -not $ours
    if ($ours) {
      if ($DRY) { Say (T 'dry_delete' $CMD_PATH '') } else { Remove-Item -LiteralPath $CMD_PATH -Force -ErrorAction SilentlyContinue }
    }
    $left = @()
    if (Test-Path -LiteralPath $CMD_DIR -PathType Container) {
      $left = @(Get-ChildItem -LiteralPath $CMD_DIR -Force -ErrorAction SilentlyContinue | Where-Object { $_.FullName -ne $CMD_PATH })
    }
    if ($foreign -or $left.Count -gt 0) { return }
    if ($DRY) { Say (T 'cmd_path_dry_rm' $CMD_DIR); return }
    try {
      [void](Remove-UserPath $CMD_DIR)
      Remove-Item -LiteralPath $CMD_DIR -Force -ErrorAction SilentlyContinue
    } catch {}
  }
  # claude function in the PowerShell profiles: typing claude runs `sheltie run claude` (phone send/view). Mirrors wrap_block in install.sh.
  $WRAP_BEGIN = '# >>> sheltie: claude >>>'
  $WRAP_END = '# <<< sheltie: claude <<<'
  # ASCII only on purpose: Windows PowerShell 5.1 reads a BOM-less profile as ANSI.
  $WRAP_BLOCK = @'
# >>> sheltie: claude >>>
# Added by the Sheltie installer; install.ps1 -Uninstall removes it. Lines up to the end marker are overwritten on the next install.
# Turn off: install.ps1 -NoWrapClaude. Run the original claude once: $env:SHELTIE_NO_WRAP = '1' or & (Get-Command claude -CommandType Application)
function claude {
  $real = Get-Command claude -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
  if (-not $real) {
    [Console]::Error.WriteLine('claude: command not found')
    $global:LASTEXITCODE = 127
    return
  }
  $wrap = $true
  if ($env:SHELTIE_NO_WRAP -or $env:HC_TERMINAL_ID) { $wrap = $false }
  if ($wrap -and ([Console]::IsInputRedirected -or [Console]::IsOutputRedirected)) { $wrap = $false }
  if ($wrap -and ($MyInvocation.ExpectingInput -or $MyInvocation.PipelineLength -gt 1)) { $wrap = $false }
  if ($wrap -and -not (Get-Command sheltie -CommandType Application -ErrorAction SilentlyContinue)) { $wrap = $false }
  if ($wrap) {
    $hc = $false
    if ($env:LOCALAPPDATA -and (Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA 'Programs\herdr-core\hc.exe') -PathType Leaf)) { $hc = $true }
    if (-not $hc -and (Get-Command hc.exe, herdr-core.exe -CommandType Application -ErrorAction SilentlyContinue)) { $hc = $true }
    if (-not $hc) { $wrap = $false }
  }
  if ($wrap -and $args.Count -gt 0) {
    $subs = 'agents', 'attach', 'auth', 'auto-mode', 'config', 'doctor', 'gateway', 'import', 'install', 'logs', 'mcp', 'migrate-installer', 'plugin', 'plugins', 'purge', 'respawn', 'rm', 'setup-token', 'stop', 'kill', 'ultrareview', 'update', 'upgrade'
    if ($subs -ccontains [string]$args[0]) { $wrap = $false }
  }
  if ($wrap) {
    $flags = '-p', '--print', '-v', '--version', '-h', '--help', '--bg', '--background'
    foreach ($a in $args) {
      if ([string]$a -ceq '--') { break }
      if ($flags -ccontains [string]$a) { $wrap = $false; break }
    }
  }
  if ($wrap) { sheltie run claude @args } else { & $real.Source @args }
}
# <<< sheltie: claude <<<
'@
  # Execution policy of the shell that will read a profile. A profile that policy blocks (Restricted, the Windows client default) makes every new
  # PowerShell window print a PSSecurityException, so the claude block is only put where the policy allows profiles. This installer never changes a policy.
  # The Process scope is ignored (this script may run under -ExecutionPolicy Bypass or irm | iex); MachinePolicy, UserPolicy, CurrentUser, LocalMachine, first defined wins.
  # SHELTIE_TEST_EXEC_POLICY / SHELTIE_TEST_EXEC_POLICY_7 (comma list in that order) and SHELTIE_TEST_PRODUCT_TYPE replace the live lookup. They exist only for tests.
  function Exec-Effective($Vals, [string]$Default) {
    foreach ($v in @($Vals)) { $s = ([string]$v).Trim(); if ($s -and $s -ne 'Undefined') { return $s } }
    return $Default
  }
  function Exec-Allows([string]$Pol) { return (@('RemoteSigned', 'Unrestricted', 'Bypass') -contains $Pol) }
  function Exec-Default([string]$Kind) {
    # All scopes Undefined: PowerShell 7 on Windows is RemoteSigned. Windows PowerShell 5.1 is Restricted on a client OS and RemoteSigned on a server OS.
    if ($Kind -eq '7') { return 'RemoteSigned' }
    $pt = $env:SHELTIE_TEST_PRODUCT_TYPE
    if (-not $pt) { try { $pt = [string](Get-CimInstance Win32_OperatingSystem -ErrorAction Stop).ProductType } catch { $pt = '1' } }
    if ($pt -eq '1') { return 'Restricted' }
    return 'RemoteSigned'
  }
  function Exec-Read([string]$Kind) {
    # The four scope values in order, or $null when they cannot be read (then the default is used).
    $order = 'MachinePolicy', 'UserPolicy', 'CurrentUser', 'LocalMachine'
    $map = @{}
    $tv = $env:SHELTIE_TEST_EXEC_POLICY
    if ($Kind -eq '7') { $tv = $env:SHELTIE_TEST_EXEC_POLICY_7 }
    if ($null -ne $tv) {
      $parts = $tv.Split(',')
      for ($k = 0; $k -lt 4; $k++) { if ($k -lt $parts.Length) { $map[$order[$k]] = $parts[$k].Trim() } }
    } elseif (($Kind -eq '5' -and $PSVersionTable.PSVersion.Major -le 5) -or ($Kind -eq '7' -and $PSVersionTable.PSVersion.Major -ge 6)) {
      try { foreach ($x in (Get-ExecutionPolicy -List)) { $map[[string]$x.Scope] = [string]$x.ExecutionPolicy } } catch { return $null }
    } else {
      $exe = ''
      if ($Kind -eq '5') { $exe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe' }
      else {
        $g = Get-Command pwsh -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($g) { $exe = $g.Source } elseif ($env:ProgramFiles) { $exe = Join-Path $env:ProgramFiles 'PowerShell\7\pwsh.exe' }
      }
      if (-not $exe -or -not (Test-Path -LiteralPath $exe -PathType Leaf)) { return $null }
      try {
        $psi = New-Object Diagnostics.ProcessStartInfo
        $psi.FileName = $exe
        $psi.Arguments = '-NoProfile -NonInteractive -Command "Get-ExecutionPolicy -List | ForEach-Object { [string]$_.Scope + ''='' + [string]$_.ExecutionPolicy }"'
        $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
        $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
        $p = [Diagnostics.Process]::Start($psi)
        $so = $p.StandardOutput.ReadToEndAsync(); $se = $p.StandardError.ReadToEndAsync()
        if (-not $p.WaitForExit(15000)) { try { $p.Kill() } catch {}; return $null }
        foreach ($ln in ($so.Result -split "`r?`n")) {
          if ($ln -match '^(\w+)=(\w+)\s*$') { $map[$Matches[1]] = $Matches[2] }
        }
      } catch { return $null }
    }
    if ($map.Count -eq 0) { return $null }
    return @($order | ForEach-Object { $map[$_] })
  }
  function Get-ProfilePolicy([string]$Kind) {
    $vals = Exec-Read $Kind
    return (Exec-Effective $vals (Exec-Default $Kind))
  }
  function Wrap-Profiles {
    # Profiles of Windows PowerShell 5.1 (always) and PowerShell 7 (pwsh installed or the file exists), under the real Documents folder (OneDrive-aware).
    $docs = $env:SHELTIE_DOCUMENTS
    if (-not $docs) { try { $docs = [Environment]::GetFolderPath('MyDocuments') } catch { $docs = '' } }
    if (-not $docs) { $docs = Join-Path $env:USERPROFILE 'Documents' }
    $ps7 = Join-Path $docs 'PowerShell\Microsoft.PowerShell_profile.ps1'
    $has7 = [bool](Get-Command pwsh -CommandType Application -ErrorAction SilentlyContinue)
    if (-not $has7 -and $env:ProgramFiles) { $has7 = Test-Path -LiteralPath (Join-Path $env:ProgramFiles 'PowerShell\7\pwsh.exe') -PathType Leaf }
    return @(
      @{ Path = (Join-Path $docs 'WindowsPowerShell\Microsoft.PowerShell_profile.ps1'); Make = $true; Kind = '5' },
      @{ Path = $ps7; Make = $has7; Kind = '7' }
    )
  }
  function Wrap-One([string]$Path, [string]$Act, [bool]$Make, [bool]$DelEmpty = $false) {
    # Put (replace) or remove the block in one profile. Text outside the block, its encoding (BOM or not, UTF-16) and its newlines stay.
    # Written to a temp file in the same folder and swapped in. A symlinked profile is left alone.
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    $latin1 = [Text.Encoding]::GetEncoding(28591)
    if ($item -and $item.PSIsContainer) { return }
    if ($item -and $item.LinkType -eq 'SymbolicLink') {
      $has = $false
      try { $has = [IO.File]::ReadAllText($Path, $latin1).Contains($WRAP_BEGIN) } catch {}
      if ($Act -eq 'install' -or $has) { Say (T 'wrap_link' $Path) }
      return
    }
    $exists = [bool]$item
    if (-not $exists -and -not ($Act -eq 'install' -and $Make)) { return }
    $bytes = New-Object byte[] 0
    if ($exists) {
      try { $bytes = [IO.File]::ReadAllBytes($Path) } catch { [Console]::Error.WriteLine((T 'wrap_fail' $Path $_.Exception.Message)); return }
    }
    $pre = New-Object byte[] 0
    $enc = $latin1
    if ($bytes.Length -ge 4 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE -and $bytes[2] -eq 0 -and $bytes[3] -eq 0) {
      [Console]::Error.WriteLine((T 'wrap_fail' $Path 'UTF-32')); return
    }
    if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
      $pre = [byte[]]$bytes[0..2]
    } elseif ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) {
      $pre = [byte[]]$bytes[0..1]; $enc = [Text.Encoding]::Unicode
    } elseif ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFE -and $bytes[1] -eq 0xFF) {
      $pre = [byte[]]$bytes[0..1]; $enc = [Text.Encoding]::BigEndianUnicode
    } elseif (-not $exists) {
      $pre = [byte[]](0xEF, 0xBB, 0xBF)  # new file: UTF-8 BOM so 5.1 reads it as UTF-8
    }
    $text = ''
    if ($exists) { $text = $enc.GetString($bytes, $pre.Length, $bytes.Length - $pre.Length) }
    $crlf = $text.Contains("`r`n") -or -not $text.Contains("`n")
    $cr = ''
    if ($crlf) { $cr = "`r" }
    $blk = @($WRAP_BLOCK.Replace("`r`n", "`n").Split("`n") | ForEach-Object { $_ + $cr })
    $lines = $text.Split("`n")
    $out = New-Object 'System.Collections.Generic.List[string]'
    $i = 0; $placed = $false; $bad = $false
    while ($i -lt $lines.Length) {
      $ln = $lines[$i]
      if ($ln.TrimEnd("`r") -ceq $WRAP_BEGIN) {
        $j = $i + 1
        while ($j -lt $lines.Length -and $lines[$j].TrimEnd("`r") -cne $WRAP_END) { $j++ }
        if ($j -ge $lines.Length) { $bad = $true; break }  # no end marker: we cannot tell what is ours, leave the file alone
        if ($Act -eq 'install') {
          if (-not $placed) { $out.AddRange([string[]]$blk); $placed = $true }
        } elseif ($out.Count -gt 1 -and $out[$out.Count - 1].TrimEnd("`r") -eq '') {
          $out.RemoveAt($out.Count - 1)  # also take the blank line put before the block
        }
        $i = $j + 1
        continue
      }
      $out.Add($ln)
      $i++
    }
    if ($bad) { [Console]::Error.WriteLine((T 'wrap_noend' $Path)); return }
    if ($Act -eq 'install' -and -not $placed) {
      if ($out.Count -gt 0 -and $out[$out.Count - 1] -eq '') { $out.RemoveAt($out.Count - 1) }
      if ($out.Count -gt 0) {
        if ($crlf -and -not $out[$out.Count - 1].EndsWith("`r")) { $out[$out.Count - 1] += "`r" }  # last line had no newline yet
        $out.Add($cr)
      }
      $out.AddRange([string[]]$blk)
      $out.Add('')
    }
    $new = [string]::Join("`n", $out.ToArray())
    if ($new -ceq $text) { return }
    if ($DRY) {
      if ($Act -eq 'install') { Say (T 'wrap_dry_add' $Path) } else { Say (T 'wrap_dry_rm' $Path) }
      return
    }
    if ($Act -eq 'remove' -and $DelEmpty -and $new.Trim().Length -eq 0) {
      # Only our block was in the file (and we are taking it out because the policy blocks profiles): the file is ours, an empty profile helps nobody, so delete it.
      try { Remove-Item -LiteralPath $Path -Force -ErrorAction Stop } catch { [Console]::Error.WriteLine((T 'wrap_fail' $Path $_.Exception.Message)); return }
      Say (T 'wrap_removed' $Path)
      return
    }
    $body = $enc.GetBytes($new)
    $all = New-Object byte[] ($pre.Length + $body.Length)
    [Buffer]::BlockCopy($pre, 0, $all, 0, $pre.Length)
    [Buffer]::BlockCopy($body, 0, $all, $pre.Length, $body.Length)
    $dir = Split-Path -Parent $Path
    $tmp = Join-Path $dir ('.' + (Split-Path -Leaf $Path) + '.' + [guid]::NewGuid().ToString('N').Substring(0, 8) + '.tmp')
    try {
      if (-not (Test-Path -LiteralPath $dir -PathType Container)) { [void](New-Item -ItemType Directory -Force -Path $dir) }
      [IO.File]::WriteAllBytes($tmp, $all)
      if ($exists) {
        try { [IO.File]::Replace($tmp, $Path, $null) } catch { Move-Item -LiteralPath $tmp -Destination $Path -Force }
      } else {
        Move-Item -LiteralPath $tmp -Destination $Path -Force
      }
    } catch {
      [Console]::Error.WriteLine((T 'wrap_fail' $Path $_.Exception.Message))
      return
    } finally {
      Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    }
    if ($Act -eq 'install') { Say (T 'wrap_added' $Path) } else { Say (T 'wrap_removed' $Path) }
  }
  function Wrap-Apply([string]$Act) {
    foreach ($e in (Wrap-Profiles)) {
      if ($Act -ne 'install') { Wrap-One $e.Path $Act ([bool]$e.Make); continue }
      $ex = Test-Path -LiteralPath $e.Path -PathType Leaf
      if (-not ($ex -or $e.Make)) { continue }
      $pol = Get-ProfilePolicy $e.Kind
      if (-not (Exec-Allows $pol)) {
        Say (T 'wrap_policy' $e.Path $pol)
        Wrap-One $e.Path 'remove' $false $true
        continue
      }
      Wrap-One $e.Path $Act ([bool]$e.Make)
      $script:WrapAdded++
    }
  }
  function Wrap-Main {
    # Decide (-NoWrapClaude: no and remember, config wrap_claude false: no, console: ask with default Y, else yes), then add or remove. Returns $true when added.
    $wrap = $true; $save = $false
    $c = Read-Config
    if ($NOWRAP) { $wrap = $false; $save = $true }
    elseif ($c -and $c.wrap_claude -eq $false) { $wrap = $false }
    elseif (-not $HC) { return $false }  # sheltie run needs hc: without it the function only passes through, so do not ask or change
    elseif (-not $DRY -and [Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
      $ans = ''
      try { $ans = [string](Read-Host (T 'wrap_ask').TrimEnd()) } catch { $ans = '' }
      if ($ans -match '^[nN]') { $wrap = $false; $save = $true }
    }
    if ($wrap) { $script:WrapAdded = 0; Wrap-Apply 'install'; return ($script:WrapAdded -gt 0) }
    if ($save -and -not $DRY) {
      try {
        $c = Read-Config
        $c | Add-Member -NotePropertyName wrap_claude -NotePropertyValue $false -Force
        [IO.File]::WriteAllText("$CONFIG.tmp", ($c | ConvertTo-Json -Depth 10), (New-Object System.Text.UTF8Encoding($false)))
        Move-Item -LiteralPath "$CONFIG.tmp" -Destination $CONFIG -Force
      } catch { [Console]::Error.WriteLine((T 'wrap_cfg_fail' $CONFIG)) }
    }
    Wrap-Apply 'remove'
    return $false
  }
  function Funnel-On {
    # True if Funnel (public internet) is on for this port. False if it cannot be determined.
    $raw = (& $TS serve status --json 2>&1 | NoErr | Out-String)
    try { $d = $raw | ConvertFrom-Json } catch { return $false }
    if (-not $d -or -not $d.AllowFunnel) { return $false }
    foreach ($p in $d.AllowFunnel.PSObject.Properties) {
      if ($p.Value -and $p.Name.EndsWith(":$PORT")) { return $true }
    }
    return $false
  }
  function Port-Open([int]$P) {
    # Listening sockets from the TCP table (a connect test is fooled by a full backlog). Only loopback/any:
    # tailscale serve listens on the same port number on the tailnet address.
    if (Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue) {
      try {
        $l = @(Get-NetTCPConnection -LocalPort $P -State Listen -ErrorAction SilentlyContinue |
          Where-Object { @('127.0.0.1', '0.0.0.0', '::', '::1') -contains $_.LocalAddress })
        return ($l.Count -gt 0)
      } catch {}
    }
    $c = New-Object Net.Sockets.TcpClient
    try {
      $iar = $c.BeginConnect('127.0.0.1', $P, $null, $null)
      if (-not $iar.AsyncWaitHandle.WaitOne(500)) { return $false }
      $c.EndConnect($iar)
      return $true
    } catch { return $false } finally { $c.Close() }
  }
  # Stop the old server and wait until its port is free. schtasks /End returns before the process exits,
  # so without this wait the old server still answers health (false success) and the new one cannot bind.
  # If our server file still holds the port after the wait, kill that process (not hook calls).
  function Stop-Old([int[]]$Ports, [switch]$NoDie, [string]$Task = $TASK, [string]$Srv = $SERVER) {
    $rc = Run 'schtasks' @('/End', '/TN', $Task) -Quiet
    if ($DRY -or $Ports.Count -eq 0) { return }
    $wait = 15
    if ($env:SHELTIE_STOP_WAIT -match '^[0-9]+$') { $wait = [int]$env:SHELTIE_STOP_WAIT }
    $deadline = (Get-Date).AddSeconds($wait)
    $killed = $false
    while ($true) {
      $busy = @($Ports | Select-Object -Unique | Where-Object { Port-Open $_ })
      if ($busy.Count -eq 0) { return }
      if ((Get-Date) -ge $deadline) {
        if ($killed) {
          if ($NoDie) { return }
          Die 9 (T 'port_busy' ($busy -join ', '))
        }
        foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue)) {
          $cl = [string]$p.CommandLine
          if ($cl.IndexOf($Srv, [StringComparison]::OrdinalIgnoreCase) -ge 0 -and -not ($cl -match '\shook(\s|$)')) {
            Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
          }
        }
        $killed = $true
        $deadline = (Get-Date).AddSeconds(5)
      }
      Start-Sleep -Milliseconds 200
    }
  }
  # Rewrite absolute or ~ paths inside the config that point into the old config folder (apns_key_path etc.).
  $FIXPATHS_PY = @'
import json, os, sys
p, old, new = sys.argv[1:4]
home = os.path.expanduser("~")
nc = os.path.normcase
def fix(v):
    if isinstance(v, dict):
        return {k: fix(x) for k, x in v.items()}
    if isinstance(v, list):
        return [fix(x) for x in v]
    if not isinstance(v, str):
        return v
    e = os.path.expanduser(v)
    if not (nc(e) == nc(old) or nc(e).startswith(nc(old) + os.sep) or nc(e).startswith(nc(old) + "/")):
        return v
    rest = e[len(old):]
    if v.startswith("~") and nc(new).startswith(nc(home)):
        rel = new[len(home):]
        if v[1:2] == "/":
            rel = rel.replace("\\", "/")
        return "~" + rel + rest
    return new + rest
c = json.load(open(p, encoding="utf-8-sig"))
n = fix(c)
if n != c:
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(n, f, indent=2)
    os.replace(p + ".tmp", p)
'@
  # An old config folder that is a link cannot be moved; a fresh token in the new place would break pairing.
  # Stop before changing anything.
  function Old-CheckLink {
    $i = Get-Item -LiteralPath $OLD_CONFIG_DIR -Force -ErrorAction SilentlyContinue
    if ($i -and ($i.Attributes -band [IO.FileAttributes]::ReparsePoint) -and -not (Test-Path -LiteralPath $CONFIG_DIR)) {
      Die 1 (T 'mig_link' $OLD_CONFIG_DIR $CONFIG_DIR)
    }
  }
  # Called once the new server file is in place, before init: stop the previous install's task (same port) and
  # move its config folder (only if the new one does not exist). If the move fails, restart the old task and stop.
  # Deleting old files waits until the new server answers health (Old-Cleanup).
  function Old-StopMove {
    if (Test-Path -LiteralPath $OLD_DATA -PathType Container) {
      Say (T 'mig_found')
      $oc = Read-Config (Join-Path $OLD_CONFIG_DIR 'config.json')
      $ports = @()
      if ($oc) { $p = 8790; if ($oc.port) { $p = [int]$oc.port }; $ports += $p }
      if ($PORT) { $ports += [int]$PORT }
      Stop-Old $ports -NoDie -Task $OLD_TASK -Srv $OLD_SERVER
    }
    if (Test-Path -LiteralPath $OLD_CONFIG_DIR -PathType Container) {
      if (Test-Path -LiteralPath $CONFIG_DIR) {
        Say (T 'mig_keep' $CONFIG_DIR $OLD_CONFIG_DIR)
      } elseif ($DRY) {
        Say (T 'mig_dry_mv' $OLD_CONFIG_DIR $CONFIG_DIR)
      } else {
        $moved = $false
        try { Move-Item -LiteralPath $OLD_CONFIG_DIR -Destination $CONFIG_DIR -ErrorAction Stop; $moved = $true } catch {}
        if (-not $moved) {
          if (Test-Path -LiteralPath $OLD_DATA -PathType Container) { $rc = Run 'schtasks' @('/Run', '/TN', $OLD_TASK) -Quiet }
          Die 1 (T 'mig_fail' $OLD_CONFIG_DIR $CONFIG_DIR)
        }
        if (Test-Path -LiteralPath $CONFIG) {
          $fix = Join-Path ([IO.Path]::GetTempPath()) ('fixpaths.' + [guid]::NewGuid().ToString('N').Substring(0, 8) + '.py')
          [IO.File]::WriteAllText($fix, $FIXPATHS_PY, (New-Object System.Text.UTF8Encoding($false)))
          try { & $PY $fix $CONFIG $OLD_CONFIG_DIR $CONFIG_DIR 2>&1 | Out-Null; $frc = $LASTEXITCODE } catch { $frc = 1 }
          finally { Remove-Item -LiteralPath $fix -Force -ErrorAction SilentlyContinue }
          if ($frc -ne 0) { Die 1 (T 'mig_fix_fail' $CONFIG $CONFIG_DIR) }
        }
        Say (T 'mig_moved' $OLD_CONFIG_DIR $CONFIG_DIR)
      }
    }
  }
  # After the new server answered health: delete the old task and install folder. If a hook file still calls the
  # old server file, keep the folder and warn.
  function Old-Cleanup {
    if (-not (Test-Path -LiteralPath $OLD_DATA -PathType Container)) { return }
    $rc = Run 'schtasks' @('/Delete', '/TN', $OLD_TASK, '/F') -Quiet
    $left = @()
    # Dry-run does not change hook files: if hooks would be updated, count them as updated.
    if (-not ($DRY -and -not $NOHOOKS)) {
      $hookFiles = @((Join-Path $env:USERPROFILE '.claude\settings.json'), (Join-Path $env:USERPROFILE '.codex\hooks.json'),
        (Join-Path $env:USERPROFILE '.qwen\settings.json'), (Join-Path $env:USERPROFILE '.config\opencode\plugins\sheltie.js'),
        (Join-Path $env:USERPROFILE '.gemini\config\hooks.json'))
      foreach ($f in $hookFiles) {
        if ((Test-Path -LiteralPath $f -PathType Leaf) -and ([IO.File]::ReadAllText($f).Contains($OLD_SERVER_NAME))) { $left += $f }
      }
    }
    if ($left.Count -gt 0) {
      [Console]::Error.WriteLine((T 'mig_hooks_left' ($left -join ', ') $OLD_DATA $OLD_SERVER_NAME))
      $oldCopy = Join-Path $OLD_DATA 'windows-task.xml'
      if ($DRY) { Say (T 'dry_delete' $oldCopy '') } else { Remove-Item -LiteralPath $oldCopy -Force -ErrorAction SilentlyContinue }
    } elseif ($DRY) {
      Say (T 'dry_delete' $OLD_DATA '')
    } else {
      # The old server can still be exiting (its working folder is $OLD_DATA, which blocks deleting the folder):
      # end what is left of it, then retry for a few seconds (7950: an empty folder stayed behind).
      foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue)) {
        $cl = [string]$p.CommandLine
        if ($cl.IndexOf($OLD_SERVER, [StringComparison]::OrdinalIgnoreCase) -ge 0 -and -not ($cl -match '\shook(\s|$)')) {
          Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        }
      }
      for ($i = 0; $i -lt 20 -and (Test-Path -LiteralPath $OLD_DATA); $i++) {
        Remove-Item -LiteralPath $OLD_DATA -Recurse -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $OLD_DATA) { Start-Sleep -Milliseconds 500 }
      }
    }
  }
  function Fill-Template([string]$Text, $Map) {
    foreach ($k in $Map.Keys) {
      $Text = $Text.Replace("@$k@", [Security.SecurityElement]::Escape([string]$Map[$k]))
    }
    return $Text
  }
  # Task XML text: deploy\windows-task.xml.in next to this file, else the built-in copy (same text, tested).
  # With a test task name (SHELTIE_TASK) the server runs through serve-test.py, which sets this installer's
  # USERPROFILE/LOCALAPPDATA/SHELTIE_TASK/SHELTIE_ENV_KEY first (Task Scheduler has no per-task environment).
  function Task-Xml([string]$Here) {
    $tpl = $TASK_XML_BUILTIN.Replace('@XML_COMMENT@', (T 'xml_comment')).Replace('@XML_DESC@', (T 'xml_desc'))
    if ($Here -and (Test-Path -LiteralPath (Join-Path $Here 'deploy\windows-task.xml.in') -PathType Leaf)) {
      $tpl = [IO.File]::ReadAllText((Join-Path $Here 'deploy\windows-task.xml.in'), (New-Object System.Text.UTF8Encoding($false)))
    }
    $userName = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $xml = Fill-Template $tpl @{ PYTHONW = $PYW; SERVER = $SERVER; USER = $userName; WORKDIR = $DATA }
    if ($env:SHELTIE_TASK) {
      $launcher = Join-Path $DATA 'serve-test.py'
      $envMap = @{ USERPROFILE = $env:USERPROFILE; LOCALAPPDATA = $env:LOCALAPPDATA; SHELTIE_TASK = $env:SHELTIE_TASK }
      if ($env:SHELTIE_ENV_KEY) { $envMap.SHELTIE_ENV_KEY = $env:SHELTIE_ENV_KEY }
      # Base64 so quotes/backslashes in paths cannot break the Python literal.
      $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($envMap | ConvertTo-Json -Compress)))
      $code = "import base64, json, os, runpy, sys`nos.environ.update(json.loads(base64.b64decode('$b64').decode('utf-8')))`nsys.argv = sys.argv[1:]`nrunpy.run_path(sys.argv[0], run_name='__main__')`n"
      [IO.File]::WriteAllText($launcher, $code, (New-Object System.Text.UTF8Encoding($false)))
      $xml = $xml.Replace('<Arguments>"', '<Arguments>"' + [Security.SecurityElement]::Escape($launcher) + '" "')
    }
    return $xml
  }
  function Update-Status([string]$Result, [string]$Ver, [string]$From, [string]$Reason, [bool]$Transient = $false) {
    # The server reads this on its next start. Transient failures (no answer in time, port busy, write errors) are retried
    # by the server and only the third one makes the version permanently failed; other failures are permanent at once.
    $p = Join-Path $CONFIG_DIR $UPDATE_STATUS_NAME
    try {
      $o = [ordered]@{ result = $Result; version = $Ver; from = $From; reason = $Reason; transient = $Transient; time = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() }
      [IO.File]::WriteAllText("$p.tmp", ($o | ConvertTo-Json -Compress), (New-Object System.Text.UTF8Encoding($false)))
      Move-Item -LiteralPath "$p.tmp" -Destination $p -Force
    } catch { [Console]::Error.WriteLine((T 'upd_status_fail' $p)) }
  }
  function Server-Version([string]$Path) {
    # SERVER_VERSION line, same shape as SERVER_VERSION_LINE_RE in server/sheltie.py.
    try { $t = [IO.File]::ReadAllText($Path) } catch { return '' }
    $m = [regex]::Match($t, '(?m)^SERVER_VERSION = "([^"\r\n]*)"[ \t]*\r?$')
    if ($m.Success) { return $m.Groups[1].Value }
    return ''
  }
  function Version-Key([string]$V) {
    $m = [regex]::Match($V, '^(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})$')
    if (-not $m.Success) { return $null }
    return ([long]$m.Groups[1].Value * 10000000000) + ([long]$m.Groups[2].Value * 100000) + [long]$m.Groups[3].Value
  }
  function Wait-Version([string]$Want, [double]$Since, [int]$Seconds, [string]$Token, [string]$Port) {
    # True when a server started after $Since answers /api/health with $Want (any version if $Want is empty).
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ($true) {
      try {
        $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$Port/api/health" -Headers @{ Authorization = "Bearer $Token" } -TimeoutSec 3
        if ($r.StatusCode -eq 200) {
          $body = $r.Content
          if ($body -is [byte[]]) { $body = [Text.Encoding]::UTF8.GetString($body) }
          $d = $body | ConvertFrom-Json
          if (((-not $Want) -or ([string]$d.server_version -eq $Want)) -and ([double]$d.started -ge $Since)) { return $true }
        }
      } catch {}
      if ((Get-Date) -ge $deadline) { return $false }
      Start-Sleep -Seconds 1
    }
  }
  # Web screen files (install folder web\) through the server file's web-install (same name rules and atomic swap as
  # install_web in server/sheltie.py). Returns its exit code: 0 placed, 3 the release has no web files, else failed
  # (the old web\ is left as it was).
  function Web-Install([string]$Srv, [string[]]$A) {
    $ErrorActionPreference = 'Continue'  # function scope: native stderr lines must not throw
    $oldUtf8 = $env:PYTHONUTF8
    $env:PYTHONUTF8 = '1'
    $rc = 1
    try {
      $lines = @(& $PY $Srv 'web-install' @A 2>&1 | ForEach-Object { "$_" })
      $rc = $LASTEXITCODE
      foreach ($l in $lines) { if ("$l".Trim()) { Say "$l" } }
    } catch {
      $rc = 1
    } finally {
      $env:PYTHONUTF8 = $oldUtf8
    }
    if ($null -eq $rc) { $rc = 1 }
    return [int]$rc
  }
  # Print the PC web screen address with the server's `web` command (never the token).
  function Show-WebUrl {
    $ErrorActionPreference = 'Continue'  # function scope: native stderr lines must not throw
    $oldUtf8 = $env:PYTHONUTF8
    $env:PYTHONUTF8 = '1'
    $rc = 1
    $wl = @()
    try {
      $wl = @(& $PY $SERVER 'web' 2>&1 | ForEach-Object { "$_" })
      $rc = $LASTEXITCODE
    } catch { $rc = 1 } finally { $env:PYTHONUTF8 = $oldUtf8 }
    if ($rc -eq 0) { foreach ($l in $wl) { if ("$l".Trim()) { Say "$l" } } } else { Say (T 'web_fallback' $PORT) }
  }
  # Undo this update's web files: back to web.prev, or remove web\ (and the empty web.prev marker) when there was none
  # before.
  function Web-Rollback {
    if (-not $script:webSet) { return }
    $script:webSet = $false
    try {
      if ($script:hadWeb -and (Test-Path -LiteralPath "$WEB_DIR.prev" -PathType Container)) {
        if (Test-Path -LiteralPath $WEB_DIR) { Remove-Item -LiteralPath $WEB_DIR -Recurse -Force -ErrorAction Stop }
        Move-Item -LiteralPath "$WEB_DIR.prev" -Destination $WEB_DIR -ErrorAction Stop
      } elseif (-not $script:hadWeb) {
        if (Test-Path -LiteralPath $WEB_DIR) { Remove-Item -LiteralPath $WEB_DIR -Recurse -Force -ErrorAction Stop }
        if (Test-Path -LiteralPath "$WEB_DIR.prev") { Remove-Item -LiteralPath "$WEB_DIR.prev" -Recurse -Force -ErrorAction Stop }
      }
    } catch { [Console]::Error.WriteLine((T 'upd_web_rb' "$WEB_DIR.prev")) }
  }
  function Update-Fail([string]$Why, [switch]$Permanent) {
    # Before the server file changed. -Permanent: the release itself is wrong (syntax, version line).
    Web-Rollback
    [Console]::Error.WriteLine((T 'upd_abort' $Why))
    if (Test-Path -LiteralPath $CONFIG_DIR -PathType Container) { Update-Status 'failed' $script:NEWV $script:OLDV $Why (-not $Permanent) }
    $global:HRCode = 1
    throw 'HRExit'
  }
  # Server auto-update (-Update): started detached by the server with the downloaded server file in SHELTIE_SRC.
  # Config, token and devices are only read. No tailscale, hc install or pairing. Rolls back if the new version is silent.
  function Update-Main {
    $now = { [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000.0 }
    $script:NEWV = ''
    $script:OLDV = ''
    $script:webSet = $false
    $script:hadWeb = $false
    if (-not (Test-Path -LiteralPath $CONFIG -PathType Leaf)) { Update-Fail (T 'upd_nocfg' $CONFIG) }
    if (-not (Test-Path -LiteralPath $SERVER -PathType Leaf)) { Update-Fail (T 'upd_noserver' $SERVER) }
    $src = $env:SHELTIE_SRC
    if (-not $src -or -not (Test-Path -LiteralPath $src -PathType Leaf)) { Update-Fail (T 'upd_nosrc' $src) }
    & $PY -c "import sys; compile(open(sys.argv[1], encoding='utf-8-sig').read(), sys.argv[1], 'exec')" $src 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { Update-Fail (T 'upd_badpy' $src) -Permanent }
    $script:NEWV = Server-Version $src
    if (-not $script:NEWV) { Update-Fail (T 'upd_nover' $src) -Permanent }
    $script:OLDV = Server-Version $SERVER
    $nk = Version-Key $script:NEWV
    $ok = ($null -ne $nk)
    if ($ok -and $script:OLDV) { $okey = Version-Key $script:OLDV; $ok = ($null -ne $okey) -and ($nk -gt $okey) }
    if (-not $ok) { Update-Fail (T 'upd_down' $script:OLDV $script:NEWV) -Permanent }
    $cfg = Read-Config
    $token = ''
    if ($cfg) { $token = [string]$cfg.token }
    if (-not $token) { Update-Fail (T 'upd_token' $CONFIG) }
    $port = [string](Config-Port)
    $wait = 120
    if ($env:SHELTIE_UPDATE_WAIT -match '^[0-9]+$') { $wait = [int]$env:SHELTIE_UPDATE_WAIT }
    $oldv = $script:OLDV
    if (-not $oldv) { $oldv = '?' }
    Say (T 'upd_start' $oldv $script:NEWV)
    # Web files: the folder the server downloaded and hash-checked (SHELTIE_WEB). Without it (started by an older server
    # that does not know web files) the new server file fetches them from the signed release manifest; if that fails
    # only the web screen stays as it was and the server update goes on.
    $webSrc = $env:SHELTIE_WEB
    $webMan = ''
    if ($cfg -and ($cfg.PSObject.Properties.Name -contains 'update_url') -and [string]$cfg.update_url) { $webMan = [string]$cfg.update_url }
    if (-not $webMan) { $webMan = $DEFAULT_SRC.Substring(0, $DEFAULT_SRC.LastIndexOf('/')) + '/manifest.json' }
    if ($DRY) {
      if ($webSrc) { Say (T 'dry_web' $webSrc $WEB_DIR) } else { Say (T 'dry_web' $webMan $WEB_DIR) }
      Say (T 'upd_dry' $SERVER $src $wait $script:NEWV); return
    }
    $prev = "$SERVER.prev"
    try { Copy-Item -LiteralPath $SERVER -Destination $prev -Force -ErrorAction Stop } catch { Update-Fail (T 'upd_keep' $prev) }
    $t0 = & $now
    # The server holds the port: stop it (this process is detached from it) and wait until the port is free.
    # From here on the task is always started again (finally), whatever fails.
    Stop-Old @([int]$port) -NoDie
    $script:updRan = $false
    try {
      # The task's 1-minute repetition can start a server right after the stop: stop again (it fires once a minute).
      for ($i = 0; $i -lt 2 -and (Port-Open ([int]$port)); $i++) { Stop-Old @([int]$port) -NoDie }
      if (Port-Open ([int]$port)) { Update-Fail (T 'upd_portbusy' $port) }
      # Web files while the server is stopped (it may hold a file open). Update-Fail from here undoes them (Web-Rollback).
      # A web.prev left by an earlier update is not this update's (the server must not roll back to it).
      Remove-Item -LiteralPath "$WEB_DIR.prev" -Recurse -Force -ErrorAction SilentlyContinue
      $script:hadWeb = (Test-Path -LiteralPath $WEB_DIR -PathType Container)
      if ($webSrc) {
        if (-not (Test-Path -LiteralPath $webSrc -PathType Container)) { Update-Fail (T 'upd_web_nodir' $webSrc) }
        $script:webSet = $true
        $wrc = Web-Install $src @('--dir', $WEB_DIR, '--from-dir', $webSrc, '--keep-prev')
        if ($wrc -ne 0) { $script:webSet = $false; Update-Fail (T 'upd_web_place' $WEB_DIR) }
      } else {
        $script:webSet = $true
        $wrc = Web-Install $src @('--dir', $WEB_DIR, '--manifest', $webMan, '--keep-prev')
        if ($wrc -ne 0) {
          $script:webSet = $false
          if ($wrc -ne 3) { [Console]::Error.WriteLine((T 'upd_web_skip')) }
        }
      }
      $tmp = Join-Path $DATA ('sheltie.' + [guid]::NewGuid().ToString('N').Substring(0, 8) + '.tmp')
      $placed = $false
      try {
        Copy-Item -LiteralPath $src -Destination $tmp -Force -ErrorAction Stop
        Move-Item -LiteralPath $tmp -Destination $SERVER -Force -ErrorAction Stop
        $placed = $true
      } catch {} finally { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
      if (-not $placed) { Update-Fail (T 'upd_place' $SERVER) }
      # The server file changed: any error from here on rolls back instead of leaving the task stopped.
      $reload = $false
      $good = $false
      try {
        # Start the new server first (the task's 1-minute repetition must not bring the old one back meanwhile),
        # then hooks and the command file.
        # Task: re-register only when its XML changed (the previous copy is kept for rollback).
        $xml = Task-Xml ''
        $cur = ''
        if (Test-Path -LiteralPath $TASK_COPY -PathType Leaf) { try { $cur = [IO.File]::ReadAllText($TASK_COPY) } catch {} }
        # Compare without line-ending/trailing-space differences (repo template vs built-in copy).
        $reload = (($xml -replace "`r`n", "`n").Trim() -ne ($cur -replace "`r`n", "`n").Trim())
        if ($reload) {
          if ($cur) { Copy-Item -LiteralPath $TASK_COPY -Destination "$TASK_COPY.prev" -Force -ErrorAction SilentlyContinue }
          try { [IO.File]::WriteAllText($TASK_COPY, $xml, [Text.Encoding]::Unicode) } catch {}
          $rc = Run 'schtasks' @('/Create', '/TN', $TASK, '/XML', $TASK_COPY, '/F') -Quiet
          if ($rc -ne 0) {
            # A task created from an elevated PowerShell cannot be changed from here (access denied, 7950). Keep the old
            # copy so the next update tries again, and go on with the old task definition.
            [Console]::Error.WriteLine((T 'upd_task_fail' $TASK))
            if ($cur) { try { [IO.File]::WriteAllText($TASK_COPY, $cur, [Text.Encoding]::Unicode) } catch {} }
            Remove-Item -LiteralPath "$TASK_COPY.prev" -Force -ErrorAction SilentlyContinue
            $reload = $false
          }
        }
        $script:updRan = $true
        $rc = Run 'schtasks' @('/Run', '/TN', $TASK) -Quiet
        if ($rc -ne 0) { [Console]::Error.WriteLine((T 'upd_run_fail' $TASK)) }
        if ($NOHOOKS -or ($cfg.PSObject.Properties.Name -contains 'hooks' -and $cfg.hooks -eq $false)) { Say (T 'upd_nohooks') } else { Apply-Hooks 'install' $PY }
        Install-Command
        $good = Wait-Version $script:NEWV $t0 $wait $token $port
      } catch {
        [Console]::Error.WriteLine((T 'upd_err' $_.Exception.Message))
        $good = $false
      }
      if ($good) {
        Update-Status 'ok' $script:NEWV $script:OLDV ''
        Remove-Item -LiteralPath "$TASK_COPY.prev" -Force -ErrorAction SilentlyContinue
        # Keep web.prev: if the new server crash-loops within the watch time (1 hour) the server rolls back to
        # sheltie.py.prev and web.prev together (startup_guard); it removes web.prev when the watch ends (settle).
        Say (T 'upd_ok' $script:NEWV)
        return
      }
      # Roll back to the previous server (and task XML). Write the result first so the restarted old server reads it.
      [Console]::Error.WriteLine((T 'upd_rb' $script:NEWV $wait $oldv))
      Stop-Old @([int]$port) -NoDie
      $script:updRan = $false
      $rt = Join-Path $DATA ('sheltie.' + [guid]::NewGuid().ToString('N').Substring(0, 8) + '.tmp')
      $back = $false
      try {
        Copy-Item -LiteralPath $prev -Destination $rt -Force -ErrorAction Stop
        Move-Item -LiteralPath $rt -Destination $SERVER -Force -ErrorAction Stop
        $back = $true
      } catch {} finally { Remove-Item -LiteralPath $rt -Force -ErrorAction SilentlyContinue }
      if (-not $back) { [Console]::Error.WriteLine((T 'upd_rb_copy' $prev $SERVER)) }
      Web-Rollback
      if ($reload -and (Test-Path -LiteralPath "$TASK_COPY.prev" -PathType Leaf)) {
        Move-Item -LiteralPath "$TASK_COPY.prev" -Destination $TASK_COPY -Force -ErrorAction SilentlyContinue
        $rc = Run 'schtasks' @('/Create', '/TN', $TASK, '/XML', $TASK_COPY, '/F') -Quiet
      }
      Update-Status 'rolled_back' $script:NEWV $script:OLDV (T 'upd_rb_reason' $wait $script:NEWV) $true
      $t1 = & $now
      $script:updRan = $true
      $rc = Run 'schtasks' @('/Run', '/TN', $TASK) -Quiet
      if (Wait-Version $script:OLDV $t1 $wait $token $port) { Say (T 'upd_rb_ok' $oldv) }
      else { [Console]::Error.WriteLine((T 'upd_rb_fail' $LOGFILE)) }
      $global:HRCode = 3
    } finally {
      if (-not $script:updRan) { $rc = Run 'schtasks' @('/Run', '/TN', $TASK) -Quiet }
    }
  }

  try {
    foreach ($a in $args) {
      switch -Regex ([string]$a) {
        '^--?(dry-?run)$' { $DRY = $true }
        '^--?uninstall$' { $MODE = 'uninstall' }
        '^--?no-?hooks$' { $NOHOOKS = $true }
        '^--?no-?hc$' { $NOHC = $true }
        '^--?with-?hc$' { $WITHHC = $true }
        '^--?no-?auto-?update$' { $NOAUTO = $true }
        '^--?no-?wrap-?claude$' { $NOWRAP = $true }
        '^--?update$' { $MODE = 'update' }
        '^(--?help|-h|-\?)$' { foreach ($l in $HELP_TEXT) { Say $l }; return }
        default { Die 2 (T 'unknown_opt' $a) }
      }
    }
    if ($env:SHELTIE_UNINSTALL -eq '1') { $MODE = 'uninstall' }
    if ($env:SHELTIE_DRY_RUN -eq '1') { $DRY = $true }
    if ($env:SHELTIE_NO_HOOKS -eq '1') { $NOHOOKS = $true }
    if ($env:SHELTIE_NO_WRAP_CLAUDE -eq '1') { $NOWRAP = $true }
    if ($env:SHELTIE_WITH_HC -eq '1') { $WITHHC = $true }
    if ($env:SHELTIE_NO_HC -eq '1') { $NOHC = $true }
    if ($TASK -notmatch '^[A-Za-z0-9 ._-]+$') { Die 2 (T 'task_bad' $TASK) }

    $PORT = $env:SHELTIE_PORT
    if ($PORT) {
      if ($PORT -notmatch '^[0-9]+$') { Die 2 (T 'port_nan' $PORT) }
      if ($PORT.Length -gt 5 -or [int]$PORT -lt 1 -or [int]$PORT -gt 65535) { Die 2 (T 'port_range' $PORT) }
    }

    if ($MODE -eq 'uninstall') {
      if (-not $PORT) { $PORT = [string](Config-Port) }
      if (Test-Path -LiteralPath $OLD_DATA -PathType Container) {
        # Previous install: stop and delete its task first (it holds the same port).
        Stop-Old @([int]$PORT) -NoDie -Task $OLD_TASK -Srv $OLD_SERVER
        $rc = Run 'schtasks' @('/Delete', '/TN', $OLD_TASK, '/F') -Quiet
        $oldCopy = Join-Path $OLD_DATA 'windows-task.xml'
        if ($DRY) { Say (T 'dry_delete' $OLD_SERVER $oldCopy) }
        else { Remove-Item -LiteralPath $OLD_SERVER, $oldCopy -Force -ErrorAction SilentlyContinue }
      }
      Stop-Old @([int]$PORT) -NoDie
      $rc = Run 'schtasks' @('/Delete', '/TN', $TASK, '/F') -Quiet
      if ($rc -ne 0) { Say (T 'no_task') }
      if ($env:SHELTIE_SKIP_TAILSCALE -ne '1') {
        $TS = Find-Tailscale
        if ($TS) {
          $rc = Run $TS @('serve', "--https=$PORT", 'off')
          if ($rc -ne 0) { Say (T 'serve_off_fail') }
        }
      }
      if ($DRY) { Say (T 'dry_delete' $SERVER $TASK_COPY) }
      else { Remove-Item -LiteralPath $SERVER, $TASK_COPY -Force -ErrorAction SilentlyContinue }
      Uninstall-Command
      Wrap-Apply 'remove'
      if (-not $NOHOOKS) {
        $upy = Find-Python
        if ($upy) { Apply-Hooks 'uninstall' $upy } else { Say (T 'hk_nopy') }
      }
      $kept = $CONFIG_DIR
      if (-not (Test-Path -LiteralPath $CONFIG_DIR) -and (Test-Path -LiteralPath $OLD_CONFIG_DIR)) { $kept = $OLD_CONFIG_DIR }
      Say (T 'uninstalled' $kept)
      return
    }

    # ---- 1. checks
    # Health must come from a server started after this point (not the old one still exiting).
    $T0 = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000.0
    if ([Environment]::OSVersion.Platform -ne 'Win32NT') { Die 1 (T 'win_only') }

    $PY = $null
    if ($MODE -eq 'update') { $PY = Task-Python }
    if (-not $PY) { $PY = Find-Python }
    if (-not $PY) { Die 1 (T 'no_python') }
    & $PY -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { Die 1 (T 'old_python' $PY) }
    $PYW = Join-Path (Split-Path -Parent $PY) 'pythonw.exe'
    if (-not (Test-Path -LiteralPath $PYW -PathType Leaf)) { $PYW = $PY }
    if ($MODE -eq 'update') { Update-Main; return }

    $HC = Find-Hc
    $HC_TRY = (-not $HC) -and (-not $env:SHELTIE_HC)

    $TS = $null
    if ($env:SHELTIE_SKIP_TAILSCALE -ne '1') {
      $TS = Find-Tailscale
      if (-not $TS) { Die 1 (T 'no_ts') }
      $running = $false
      try {
        $st = (& $TS status --json 2>&1 | NoErr | Out-String) | ConvertFrom-Json
        $running = ($st.BackendState -eq 'Running')
      } catch {}
      if (-not $running) { Die 1 (T 'ts_logged_out') }
    }

    Old-CheckLink

    # Only after the checks above pass: do not leave hc installed by an install that dies at the tailscale check.
    if ($HC_TRY) { $HC = Install-Hc }
    if (-not $HC) { $HC = '' }

    # ---- 2. server file
    $SRC = $env:SHELTIE_SRC
    # With irm | iex there is no script path. Use sibling files only when run as a file.
    $HERE = ''
    $self = $PSCommandPath
    if ($self -and $self -like '*install.ps1' -and (Test-Path -LiteralPath $self -PathType Leaf)) { $HERE = Split-Path -Parent $self }
    if (-not $SRC -and $HERE -and (Test-Path -LiteralPath (Join-Path $HERE 'server\sheltie.py') -PathType Leaf)) {
      $SRC = Join-Path $HERE 'server\sheltie.py'
    }
    if (-not $SRC) { $SRC = $DEFAULT_SRC }
    if ($SRC -like 'http://*') { Die 1 (T 'src_https' $SRC) }

    if ($DRY) {
      Say (T 'dry_mkdir' $DATA)
      Say (T 'dry_copy' $SRC $SERVER)
    } else {
      New-Item -ItemType Directory -Force -Path $DATA | Out-Null
      $tmp = Join-Path $DATA ('sheltie.' + [guid]::NewGuid().ToString('N').Substring(0, 8) + '.tmp')
      try {
        if ($SRC -like 'https://*') {
          try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
          } catch {}
          try { Invoke-WebRequest -UseBasicParsing -Uri $SRC -OutFile $tmp } catch { Die 1 (T 'dl_fail' $SRC) }
        } else {
          if (-not (Test-Path -LiteralPath $SRC -PathType Leaf)) { Die 1 (T 'src_missing' $SRC) }
          Copy-Item -LiteralPath $SRC -Destination $tmp -Force
        }
        if (-not (Test-Path -LiteralPath $tmp) -or (Get-Item -LiteralPath $tmp).Length -eq 0) { Die 1 (T 'src_empty' $SRC) }
        & $PY -c "import sys; compile(open(sys.argv[1], encoding='utf-8-sig').read(), sys.argv[1], 'exec')" $tmp 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { Die 1 (T 'src_badpy' $SRC) }
        if ($SRC -eq $DEFAULT_SRC) {
          # Must match the release manifest (the installed server checks the manifest signature on updates).
          $man = $DEFAULT_SRC.Substring(0, $DEFAULT_SRC.LastIndexOf('/')) + '/manifest.json'
          $want = ''
          try {
            $mr = Invoke-WebRequest -UseBasicParsing -Uri $man
            $mt = $mr.Content
            if ($mt -is [byte[]]) { $mt = [Text.Encoding]::UTF8.GetString($mt) }
            $want = [string](($mt | ConvertFrom-Json).files.'sheltie.py')
          } catch { Die 1 (T 'src_manifest_fail' $man) }
          if ((Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash.ToLower() -ne $want.ToLower()) { Die 1 (T 'src_hash' $SRC) }
        }
        # A running server may hold the file and the port: stop it and wait for it to exit before replacing.
        # Old port only if a config exists (fresh install: nothing of ours is running).
        # A previous install still holding the port is stopped right after this (Old-StopMove).
        $ports = @()
        if (Test-Path -LiteralPath $CONFIG) { $ports += Config-Port }
        if ($PORT -and -not (Test-Path -LiteralPath $OLD_DATA -PathType Container)) { $ports += [int]$PORT }
        Stop-Old $ports
        Move-Item -LiteralPath $tmp -Destination $SERVER -Force
      } finally {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
      }
    }
    # ---- 2a. web screen files (install folder web\): web\ next to a local server file (install from the repo), else
    # manifest.json next to an https server file (signature, version and hashes checked). A failure only leaves the web
    # screen out (the next update fills it); the install goes on.
    $wArgs = $null
    $wFrom = ''
    if ($SRC -like 'https://*') {
      $wFrom = $SRC.Substring(0, $SRC.LastIndexOf('/')) + '/manifest.json'
      $wArgs = @('--dir', $WEB_DIR, '--manifest', $wFrom)
    } else {
      $wFrom = Join-Path (Split-Path -Parent $SRC) 'web'
      if (Test-Path -LiteralPath $wFrom -PathType Container) {
        $wFrom = (Resolve-Path -LiteralPath $wFrom).Path
        $wArgs = @('--dir', $WEB_DIR, '--from-dir', $wFrom)
      }
    }
    if (-not $wArgs) { Say (T 'web_none' $wFrom) }
    elseif ($DRY) { Say (T 'dry_web' $wFrom $WEB_DIR) }
    elseif ((Web-Install $SERVER $wArgs) -ne 0) { [Console]::Error.WriteLine((T 'web_fail')) }
    # Previous install: only now that the new server file is in place (and before init makes a new token).
    Old-StopMove
    if ($DRY) { Say (T 'dry_init' $PY $SERVER) }
    else {
      & $PY $SERVER init | Out-Host
      # Reflect the hc path and (if given) the port in the config.
      $c = Read-Config
      if (-not $c) { Die 1 (T 'cfg_read' $CONFIG) }
      try {
        $c | Add-Member -NotePropertyName hc_path -NotePropertyValue $HC -Force
        if ($PORT) { $c | Add-Member -NotePropertyName port -NotePropertyValue ([int]$PORT) -Force }
        # -NoHooks is remembered so auto-update leaves hooks alone too; -NoAutoUpdate is kept on later reinstalls.
        if ($NOHOOKS) { $c | Add-Member -NotePropertyName hooks -NotePropertyValue $false -Force }
        else { $c.PSObject.Properties.Remove('hooks') }
        if ($NOAUTO) { $c | Add-Member -NotePropertyName auto_update -NotePropertyValue $false -Force }
        $utf8 = New-Object System.Text.UTF8Encoding($false)
        [IO.File]::WriteAllText("$CONFIG.tmp", ($c | ConvertTo-Json -Depth 10), $utf8)
        Move-Item -LiteralPath "$CONFIG.tmp" -Destination $CONFIG -Force
      } catch { Die 1 (T 'cfg_write' $CONFIG) }
      $PORT = [string](Config-Port)
    }
    if (-not $PORT) { $PORT = '8790' }

    # ---- 2b. Claude Code / Codex hooks (python.exe, not pythonw: the hook needs stdout)
    if ($NOHOOKS) { Say (T 'hk_off') } else { Apply-Hooks 'install' $PY }

    # ---- 2c. sheltie command
    Install-Command

    # ---- 2d. claude function in the PowerShell profiles (-Update never gets here)
    $wrapDone = Wrap-Main

    # ---- 3. Task Scheduler
    if ($DRY) {
      Say (T 'dry_xml' $TASK_COPY $PYW $SERVER $LOGFILE)
    } else {
      $xml = Task-Xml $HERE
      try { [IO.File]::WriteAllText($TASK_COPY, $xml, [Text.Encoding]::Unicode) } catch { Die 1 (T 'xml_fail') }
    }
    $rc = Run 'schtasks' @('/Create', '/TN', $TASK, '/XML', $TASK_COPY, '/F') -Quiet
    if ($rc -ne 0) {
      Die 5 (T 'create_fail' $TASK $TASK_COPY)
    }
    $rc = Run 'schtasks' @('/Run', '/TN', $TASK) -Quiet
    if ($rc -ne 0) {
      Die 5 (T 'run_fail' $TASK $LOGFILE)
    }

    # ---- 4. tailscale serve (tailnet only, not Funnel)
    if ($TS) {
      if (-not $DRY -and (Funnel-On)) {
        [Console]::Error.WriteLine((T 'funnel1' $PORT))
        [Console]::Error.WriteLine((T 'funnel2' $TS $PORT))
        [Console]::Error.WriteLine((T 'funnel3' $TS))
        $global:HRCode = 8
        throw 'HRExit'
      }
      $stText = ''
      if (-not $DRY) { $stText = (& $TS serve status 2>&1 | NoErr | Out-String) }
      if (-not $DRY -and $stText.Contains(":$PORT ") -and $stText.Contains("proxy http://127.0.0.1:$PORT")) {
        Say (T 'serve_exists' $PORT)
      } else {
        $rc = Run $TS @('serve', '--bg', "--https=$PORT", "http://127.0.0.1:$PORT")
        if ($rc -ne 0) {
          Die 6 (T 'serve_fail' $TS $PORT)
        }
      }
    } else {
      Say (T 'ts_skipped')
    }

    # ---- 5. health
    if ($DRY) {
      Say (T 'dry_health' $PORT)
    } else {
      $cfg = Read-Config
      $token = if ($cfg) { [string]$cfg.token } else { '' }
      $tries = 10
      if ($env:SHELTIE_HEALTH_TRIES -match '^[0-9]+$') { $tries = [int]$env:SHELTIE_HEALTH_TRIES }
      $ok = $false
      $warned = $false
      for ($i = 0; $i -lt $tries; $i++) {
        try {
          $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$PORT/api/health" -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 3
          if ($r.StatusCode -eq 200) {
            $started = 0.0
            try {
              $body = $r.Content
              if ($body -is [byte[]]) { $body = [Text.Encoding]::UTF8.GetString($body) }  # PS 5.1 without Content-Type
              $started = [double](($body | ConvertFrom-Json).started)
            } catch {}
            if ($started -ge $T0) { $ok = $true; break }
            if (-not $warned) { Say (T 'old_health'); $warned = $true }
          }
        } catch {}
        Start-Sleep -Seconds 1
      }
      if (-not $ok) { Die 7 (T 'no_health' $LOGFILE) }
      Say (T 'health_ok' $PORT)
    }
    Old-Cleanup

    # ---- 6. pairing
    if ($TS) {
      if ($DRY) {
        Say (T 'dry_pair' $PY $SERVER)
      } else {
        # Print straight to the console, not through a pipe (UTF-8 forced so QR block characters do not break).
        $env:PYTHONUTF8 = '1'
        & $PY $SERVER pair
        if ($LASTEXITCODE -ne 0) {
          Die 4 (T 'pair_fail' $CONFIG)
        }
      }
    } else {
      Say (T 'pair_skipped')
    }
    # PC web screen address (no token: only where the config file is)
    if (-not $DRY) { Show-WebUrl }
    if (-not $NOHOOKS) { Say (T 'hk_restart') }
    if ($wrapDone -and -not $DRY) { Say (T 'wrap_done') }
    if ($TS -and -not $DRY) { Say (T 'next_scan') }
    if (-not $HC) { Say (T 'no_hc_done1'); Say (T 'no_hc_done2') }
  } catch {
    if ($_.Exception.Message -ne 'HRExit') {
      [Console]::Error.WriteLine((T 'unexpected' $_.Exception.Message)); if ($env:SHELTIE_DEBUG -eq '1') { [Console]::Error.WriteLine($_.InvocationInfo.PositionMessage) }
      $global:HRCode = 1
    }
  }
} @args
# Variable names are case-insensitive: capturing into $hrCode would make the Remove-Variable below delete this value too (exit code always 0).
$finalExit = $global:HRCode
Remove-Variable HRCode -Scope Global -ErrorAction SilentlyContinue
# Pass the exit code only when run as a file. exit under iex would close the window.
if ($PSCommandPath) { exit $finalExit }
