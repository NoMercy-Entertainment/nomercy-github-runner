# Open items for Fillz (2026-11-30)

29 items: 24 assigned to you, 5 more sitting in your repos without an assignee.
Order: security first, then what blocks others, then bugs, features, housekeeping.

## 1. Security (do first)
- [x] [nomercy-ci#6](https://github.com/NoMercy-Entertainment/nomercy-ci/issues/6) — external-ollama nginx 1.31.6 is in the range of CVE-2026-123633 / CVE-2026-123007
- [ ] [nomercy-ffmpeg#143](https://github.com/NoMercy-Entertainment/nomercy-ffmpeg/issues/143) — cross-spawn 7.0.6 and @vue/shared 3.5.39 in clients/npm have high advisories (not assigned)
- [x] [nomercy-ffmpeg-secrets#19](https://github.com/NoMercy-Entertainment/nomercy-ffmpeg-secrets/issues/19) — add a gitleaks scan on pull requests (private repo, no GitHub secret scanning)
- [x] [nomercy-runner-health-check#2](https://github.com/NoMercy-Entertainment/nomercy-runner-health-check/issues/2) — same gitleaks scan

## 2. Blocks others
- [x] [nomercy-github-runner#59](https://github.com/NoMercy-Entertainment/nomercy-github-runner/issues/59) — deb and rpm jobs fail on beast-unit (apt PPA label change). Server releases depend on it. Release v0.1.673 went green on 2026-11-22, but the runner image still has the PPA label problem.
- [x] [nomercy-ci#7](https://github.com/NoMercy-Entertainment/nomercy-ci/issues/7) — Proxmox disk pool nearly full: remove unused CI guests
- [x] [nomercy-ci#8](https://github.com/NoMercy-Entertainment/nomercy-ci/issues/8) — Proxmox thin pool hard limit: decide on the CI and runner disks (about 437 GB promised)
- [x] [nomercy-ci#3](https://github.com/NoMercy-Entertainment/nomercy-ci/issues/3) — give the runner without PHP a PHP toolchain, or take it out of the nomercy-tv pool
- [x] [nomercy-app-kmp#31](https://github.com/NoMercy-Entertainment/nomercy-app-kmp/issues/31) — play-inspect.yml fails on beast-unit: `gcloud: command not found` (no read of the Play tracks since 2026-07-30) — gcloud is back on every runner (2026-11-30); closed after their confirmation
- [ ] [nomercy-ffmpeg#132](https://github.com/NoMercy-Entertainment/nomercy-ffmpeg/issues/132) — publish an LGPL libmpv (Windows x64) for the KMP desktop player (not assigned; player-core-kmp#60 waits on it)

## 3. Bugs (music, crossfade, render)
- [x] [nomercy-media-server#695](https://github.com/NoMercy-Entertainment/nomercy-media-server/issues/695) — a crossfade longer than 15 s ends the session when the player reports no position during it
- [x] [nomercy-media-server#702](https://github.com/NoMercy-Entertainment/nomercy-media-server/issues/702) — plugins: an audio render whose filter graph is longer than a Windows command line cannot start
- [x] [nomercy-app-web#379](https://github.com/NoMercy-Entertainment/nomercy-app-web/issues/379) — Music with Connect on: the crossfade waits for `trackEndingSoon`, which is never emitted
- [ ] [nomercy-ffmpeg#141](https://github.com/NoMercy-Entertainment/nomercy-ffmpeg/issues/141) — lyricsalign: a walk-back longer than 0.3 s is not an onset (measured on 91 tracks) (not assigned)
- [ ] [nomercy-ffmpeg#142](https://github.com/NoMercy-Entertainment/nomercy-ffmpeg/issues/142) — lyricsalign: a phone cannot stand on silence (vocal stem below -70 dB) (not assigned)

## 4. Features
- [ ] [nomercy-app-web#380](https://github.com/NoMercy-Entertainment/nomercy-app-web/issues/380) — play a server-supplied transition between two tracks (PrepareTransition), web (labelled blocked)
- [ ] [nomercy-app-kmp#397](https://github.com/NoMercy-Entertainment/nomercy-app-kmp/issues/397) — same, KMP (labelled blocked)
- [ ] [nomercy-ffmpeg#107](https://github.com/NoMercy-Entertainment/nomercy-ffmpeg/issues/107) — upscale: AI video super-resolution filter on ggml (Real-ESRGAN Compact first) (not assigned)
- [ ] [nomercy-github-runner#9](https://github.com/NoMercy-Entertainment/nomercy-github-runner/issues/9) — Arcanum: job-completed events, a machine login, Stoney's machines in the fleet
- [ ] [nomercy-github-runner#5](https://github.com/NoMercy-Entertainment/nomercy-github-runner/issues/5) — RFC: lend runner capacity between two fleets, from the dashboard

## 5. Housekeeping and decisions
- [x] [nomercy-workspace#21](https://github.com/NoMercy-Entertainment/nomercy-workspace/issues/21) — master was replaced: re-sync your clone
- [x] [.github#57](https://github.com/NoMercy-Entertainment/.github/issues/57) — org run cleanup no longer touches your repos: choose a policy if you want one
- [x] [nomercy-ffmpeg-secrets#15](https://github.com/NoMercy-Entertainment/nomercy-ffmpeg-secrets/issues/15) and [#16](https://github.com/NoMercy-Entertainment/nomercy-ffmpeg-secrets/issues/16) — keydb_static.c committed with CRLF (duplicates: one fix closes both)
- [x] [nomercy-ci#4](https://github.com/NoMercy-Entertainment/nomercy-ci/issues/4) — audit findings (October 2026): 11 items
- [x] [nomercy-ci#5](https://github.com/NoMercy-Entertainment/nomercy-ci/issues/5) — review of open PR #2 (read-only)
- [x] [nomercy-whisper-gguf-models#3](https://github.com/NoMercy-Entertainment/nomercy-whisper-gguf-models/issues/3) — 39 draft releases across the whisper model repos; gguf has 0 published
- [x] [nomercy-whisper-gguf-models#2](https://github.com/NoMercy-Entertainment/nomercy-whisper-gguf-models/issues/2) — audit findings (October 2026): 4 items
- [x] [nomercy-whisper-gguf-models#1](https://github.com/NoMercy-Entertainment/nomercy-whisper-gguf-models/issues/1) — dependency audit 2026-09-29: outdated actions