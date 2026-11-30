# Mark2

Mark2 is a web application for mark recognition.

The solution (`Mark2.slnx`) contains the app project in `Mark2/`. It is a Blazor WebAssembly app built with [MudBlazor](https://mudblazor.com/), and runs entirely in the browser. It is deployed to GitHub Pages.

## Requirements

- [.NET 11 SDK](https://dotnet.microsoft.com/download/dotnet/11.0)
- `wasm-tools` workload for Release builds (AOT compilation)

```sh
% dotnet workload install wasm-tools
```

## Testing locally

```sh
% dotnet run --project Mark2
```

The dev server listens on http://localhost:5130 (https://localhost:7202 with the `https` profile).

## Build

```sh
% dotnet build                    # build all projects in the solution
% dotnet publish Mark2 -c Release -p GHPages=true -p GHPagesBase=/
```

ImageSharp 4 requires a Six Labors license key at build time. Set it in the `SixLaborsLicenseKey` environment variable, or put it in a local `sixlabors.lic` file at the repository root (ignored by git).

```sh
% SixLaborsLicenseKey=... dotnet publish Mark2 -c Release -p GHPages=true -p GHPagesBase=/
```

## Docker

`docker/` builds, serves and tests Mark2 in Docker, without installing .NET on the host. `docker/mark2.sh` wraps `docker/compose.yaml` and runs the build as the host user.

```sh
% docker/mark2.sh build          # Debug publish with the official .NET SDK image (mcr.microsoft.com/dotnet/sdk:11.0)
% docker/mark2.sh release        # Release publish (AOT); add -p:EmccLinkOptimizationFlag=-O1 if memory is short
% docker/mark2.sh up             # nginx: http://localhost:8080/ and https://<host>:8443/
% docker/mark2.sh down
```

.NET on WebAssembly needs a secure context (`crypto.subtle`), so plain HTTP works only on `localhost`. From another machine, open `https://<host>:8443/` and accept the warning for the self-signed certificate that `docker/mark2.sh up` creates in `docker/certs/` (not committed).

## Testing with generated answer sheets

`tools/testdata/gen.py` draws marks on an answer sheet PDF at the positions in its layout file, and writes the images with the expected answers (normal, light, half filled, small, overflowing and erased marks, with scanner-like distortion), and marked PDFs to print and scan. `tools/e2e/run.py` runs Mark2 in headless Chromium (Playwright) on the images and compares the downloaded spreadsheet with the expected answers. Both run in the tools container; `/in` and `/data` are `../10_in` and `../80_test` by default (`MARK2_IN` and `MARK2_DATA` change them).

```sh
% docker/mark2.sh build && docker/mark2.sh up
% docker/mark2.sh tools python3 tools/testdata/gen.py --pdf /in/sheet.pdf --layout /in/layout.xlsx --out /data/testdata
% docker/mark2.sh tools python3 tools/e2e/run.py --layout /in/layout.xlsx --data /data/testdata --out /data/e2e
```

## Deployment

Pushing to `main` runs `.github/workflows/github-pages.yml`, which publishes the app and deploys it to GitHub Pages. The license key is read from the `SIXLABORS_LICENSE_KEY` repository secret.

## Sandbox (sbx)

`sbxenv.yaml` defines a Docker sandbox with the .NET SDK installed (see the kit in `sbx/dotnet/dotnet.yaml`; it installs the SDK inside the sandbox, so Docker does not need to be running). It defaults to Google Antigravity (`agy`, via `docker.io/sbx/antigravity:latest`) and names the sandbox `mark2-<agent>`.

```sh
% sbx env run .                           # run Antigravity (agy) in mark2-antigravity
% sbx env run --env-arg agent=claude .    # or another agent kit under docker.io/sbx/ (e.g. claude, codex, shell)
```

Inside the sandbox, bind the dev server to all interfaces so it is reachable from the host on port 5130:

```sh
% dotnet run --project Mark2 --urls http://0.0.0.0:5130
```
