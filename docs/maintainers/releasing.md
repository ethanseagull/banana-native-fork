# Releasing

Status: written from the releases up to v0.3.53; edit in place when a step changes.

A release is: merged pull requests on `android`, a phone check, a signed APK, release notes, a Forgejo release, the wiki.

## Before you publish: what went wrong before

Read this list for every release. Each line is something that happened or nearly did.

- **Build from the commit you tested.** The notes must describe exactly what is in the build. A release made from a branch tip that carries extra unreleased work ships it untested and makes "no other changes" false.
- **Version.** `-PnxVersion` must be higher than every release players can be offered, previews included, and `-PnxVersionCode` one above the last. A lower number is never offered; a reused version code cannot be installed over the last.
- **Tag form.** `vX.Y.Z`, or `vX.Y.Z-preview` for the Preview channel. Nothing else is read by the updater. Apps up to 0.3.45 never offer a preview tag.
- **Install it over the previous release** on a real phone, with a game's saves present, before you publish. A different signing key, a different package name or a lower version code each fail here and nowhere else.
- **The button-icon font.** `unzip -l <apk> | grep nintendo_ext` must list the font; without fontTools the build warns and ships without it (several releases once shipped without it).
- **The release key.** Back it up in two places, never put it or its password in the repository, never publish a debug-signed APK. A lost key means every player reinstalls once more.
- **The repository's address is part of the product.** Installed apps ask `UpdateCheck.REPO` for releases and open `MainActivity.WIKI_URL`. Renaming or moving the repository, or deleting the account that used to own it, breaks both for every installed app; Forgejo redirects only while the old name stays unused. Change the address only in a release that every player can still receive, and keep the old one answering.
- **Shaders.** A change to a shader chain file or to a profile's shader inputs makes every affected player prepare again, which takes a long time on a phone. Prefer releases that change none, and say it in the notes when one does.
- **Saves and packs.** A change to where saves or packs live needs a migration with tests (`SaveMigrate`), never a move that can leave a player without a save. Never test on the only copy of a save.
- **Cached lists.** Forgejo or a proxy may serve an old releases list for minutes to hours. Publish early in the day and check that the app finds the release; do not publish and leave.
- **Update type.** Use `critical` only when every player should get it, `hotfix` for small fixes (offered to apps with Small fix updates on), `major` for the weekly release. A `critical` release is offered to everyone, so test it twice.
- **Pull requests.** Source only: no binaries, no vendored-code edits, no chain lock or header from outside (`dm/tools/pr_risk.py`). Review each one before merging, and merge with a merge commit so authors stay in the history.
- **Say what was not tested** in the notes, in words.

## 0. The release machine (once)

Releases are built on a Mac. Install: JDK 17, the Android SDK with NDK 28.2.13676358 (`android/app/local.properties` with `sdk.dir=`), the .NET 10 SDK, and a Python 3.14 environment with `lz4`, `capstone<6` and `fonttools` (the tests and the button-icon font need them). Then make the packer's native side, the **stage** every APK carries ([android/README.md](../../android/README.md)):

```bash
android/ondevice/build.sh <work dir>     # CPython for Android, Capstone, python-lz4, libnxpack, libzbicdec, libcra, the translator and SPIRV-Tools
```

Keep the work folder outside the repository and the home folder if space is short. Check the stage before each release build; the build is wrong without these:

- the stage's translator matches the repository: `strings <stage>/lib/libdmsh_xlate.so | grep -x "$(python3 dm/gfx/tools/xlate_tree.py)"` prints a line;
- `<stage>/lib/libcra.so` exists;
- no file with `zbic` in its name under `<stage>/python` (that code is GPL and must not ship as Python).

Pass it with `-PnxPackStage=<work dir>/stage` (or `NX_PACK_STAGE`).

## 1. Before you start

- Everything for the release is merged on `android` (pull requests: merge commit, never squash, so each author stays in the history). Review each pull request with [07-pr-review.md](../agents/07-pr-review.md) and `python3 dm/tools/pr_risk.py` first.
- `python3 dm/tools/contributors.py` refreshes the README's Contributors list from merged pull requests; commit it if it changed.
- Run the checks ([Checking a change](../agents/06-dev-loop.md#checking-a-change-for-android)): the unit tests, the Python tests in `dm/tools/tests` (they include `test_docs.py`, `test_wiki.py`, `test_env_switches.py`: a new `DM_` switch needs a row in `docs/env_switches.tsv`), then [a phone round](phone-rounds.md).
- **Shaders.** A release that changes a shader chain file or a game profile's shader inputs makes every affected player prepare again. Prefer releases that change none; if one must, follow the procedure in [AGENTS.md](../../AGENTS.md) (chain header, rebuild, delta manifests) and say it in the notes. The shader chain's front half runs on macOS: the translator is built from source on a Mac.

## 2. The signing key

The release app is built with your own key, named by the environment, never stored in the repository:

```bash
export NX_SIGN_STORE=/path/to/release.keystore NX_SIGN_ALIAS=<alias> NX_SIGN_PASS=<password>
```

Back the keystore up in two places. A lost key means every player reinstalls once more. Never hand the keystore or its password to anyone.

Make the key once: `keytool -genkeypair -v -keystore <file> -alias <alias> -keyalg RSA -keysize 4096 -validity 10000`. Every release of your app must be signed with it.

## 3. Build the APK

From a clean checkout of the commit you release, with fontTools importable by `python3` (see below):

```bash
cd android/app
./gradlew apk -PnxLive=true -PnxVersion=<X.Y.Z> -PnxVersionCode=<previous + 1> -PnxReleaseKind=<major|hotfix|critical>
```

The APK is written to the build's `out/` folder as `banana-native-<version>.apk`. Facts that are easy to miss:

- **Version code goes up by one per release**, `-PnxVersion` is `X.Y.Z`; a preview ends in `-preview` and uses `-PnxReleaseKind=preview`. The build fails when the kind and the notes' `Update type:` line disagree.
- **The button-icon font.** The build makes `nintendo_ext.ttf` with `dm/tools/make_ext_font.py`, which needs Python with fontTools. Without it the build only warns, and every game draws `?` for button icons. Before you publish: `unzip -l <apk> | grep nintendo_ext` must list the font. This was missed in several releases once.
- The APK's stage needs the Mario Tennis Fever helper library (`libcra.so`), a translator matching `python3 dm/gfx/tools/xlate_tree.py`, and no GPL `zbic` Python files; see [android/README.md](../../android/README.md) for the build.
- Install it on a phone over the previous release (same key) and check that the app starts and the updater answers.
- **A fork's own release host.** `-PnxUpdateSources=<list>` names where the app looks for updates, in order: `forgejo:<host>/<owner>/<name>` (Forgejo or Gitea, e.g. Codeberg) and `github:<owner>/<name>`, comma-separated. Without it the app asks the sources in `UpdateCheck.SOURCES`. A list that does not parse fails nothing at build time beyond its characters: the app logs it and asks the default sources, so check the `nxupdate` lines in logcat on the first install.
- **`-PnxUpdateRequireHash=true`** makes the app refuse an update whose APK has no SHA-256 (no API digest, no `SHA256SUMS` line). Turn it on only once every source you list publishes `SHA256SUMS` (section 5).

Then the checksum file, beside the APK in `out/`: `cd out && sha256sum *.apk > SHA256SUMS` (on a Mac: `shasum -a 256 *.apk > SHA256SUMS`). Names only, no paths.

## 4. Release notes

A Markdown file. Contents:

- One line `Update type: major` (a weekly or feature release), `hotfix` (a small fix between releases, offered only to apps with Small fix updates on, and published as a pre-release) or `critical` (a hotfix everyone should get). No line means major. The app reads it ([update kinds](../../android/README.md)).
- What changed for players, in plain sentences, with a full URL to every issue and pull request and the contributor's login so players can click through.
- What is known not to work, and whether the shaders change.
- One line pointing to the wiki.
- Say "not tested on a phone yet" in words for anything that was not.

## 5. Publish

Create the release on Forgejo (`Releases` > `New release`): tag `vX.Y.Z` on the commit you built, the notes as the body, the APK and `SHA256SUMS` as assets. Forgejo's API gives no digest of its own, so `SHA256SUMS` is what lets the app check the download's SHA-256 there (`Updater.expectedSha256`; it fetches the file at download time, so re-uploading an APK needs a new `SHA256SUMS` too: #427). Tag `vX.Y.Z` (or `vX.Y.Z-preview`): the updater ignores any other form of tag. Hotfixes and `-preview` tags are marked **pre-release**; the app reads pre-releases too and skips only drafts. Forgejo accepts an attachment of at most 100 MiB; the stable APK of v0.3.54 is 95.5 MiB, so watch its size and tell a contributor early if a change would push it over. Open the release page, download the APK and check its size and that it installs over the last release.

Forgejo can serve a cached releases list for a few minutes; the app adds a cache-busting query, so it still finds the release at once ([the entry](../reference/packing.md#the-app-says-up-to-date-though-a-newer-release-is-on-giteden-emudev)).

## 6. The wiki

`wiki/` in the repository is the source of the Forgejo wiki. After a release: update the version in Updates and Installation, the settings and features that are new (`test_wiki.py` flags missing ones), commit, then:

```bash
PUSH=1 WIKI_URL=https://git.eden-emu.dev/<owner>/BananaNative.wiki.git WIKI_GIT_NAME=<name> WIKI_GIT_EMAIL=<email> scripts/wiki_sync.sh
```

`WIKI_GIT_NAME` and `WIKI_GIT_EMAIL` are the author of the wiki commit (the script's defaults are the previous lead's: set your own). A hotfix needs no wiki push.

## 7. After

Answer the issues the release fixes (ask the reporters to test on the new version and report back). Delete branches you no longer need.
