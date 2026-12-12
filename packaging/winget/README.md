# WinGet Packaging for `ai-wrap` (`sharathchandrak.ai-wrap`)

WinGet manifests follow **WinGet Manifest Schema `1.10.0`** using a portable `.zip` archive (`InstallerType: zip`, `NestedInstallerType: portable`, `ArchiveBinariesDependOnPath: true`, `RelativeFilePath: ai-wrap\ai-wrap.exe`).

## Automated Release Output

Starting with **`v1.4.0`**, `.github/workflows/release.yml` automatically:
1. Builds `ai-wrap-<version>-windows-x64.zip` (PyInstaller `--onedir` standalone core bundle) and `.sha256`.
2. Generates the 3-file WinGet manifest set via `scripts/gen_manifests.py`:
   - `manifests/s/sharathchandrak/ai-wrap/<version>/sharathchandrak.ai-wrap.yaml`
   - `manifests/s/sharathchandrak/ai-wrap/<version>/sharathchandrak.ai-wrap.installer.yaml`
   - `manifests/s/sharathchandrak/ai-wrap/<version>/sharathchandrak.ai-wrap.locale.en-US.yaml`
3. Attaches `ai-wrap-<version>-package-manifests.zip` to the GitHub Release.

## Validate & Submit to `microsoft/winget-pkgs`

Extract `ai-wrap-<version>-package-manifests.zip` locally on Windows, verify the manifest directory, and open a PR against `microsoft/winget-pkgs` (or automate with `wingetcreate submit`):

```powershell
winget validate --manifest .\winget\manifests\s\sharathchandrak\ai-wrap\<version>
```

Once accepted into `winget-pkgs`, Windows users can install with:

```powershell
winget install --exact --id sharathchandrak.ai-wrap
```
