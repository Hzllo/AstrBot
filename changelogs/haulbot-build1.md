# HaulBot Build 1 — 2026-12-01

HaulBot is HAULGO LOGISTICS' branded AstrBot distribution. Core compatibility remains 4.30.0-beta.2.

- Replaced application branding in login, navigation, ChatUI and About, and retained upstream attribution and AGPL notices.
- Changed product updates to full, manually installed HaulBot packages. Removed online Core/WebUI replacement and official announcement/sponsorship UI.
- Packaged data defaults to ~/.haulbot. Upstream usage metrics are disabled for new installations and managed Desktop backends.
- Locally built Dashboard assets include the matching Core version marker. Technical plugin APIs, authentication and bundle integrity checks remain in place.
- Settings → About now shows the HaulBot identity, build, corresponding source links and upstream license attribution.
- Integrated upstream first-use setup and the macOS toolbar inset. The guide uses HaulBot branding; existing accounts can reopen it through Settings → Maintenance → Reopen setup. Core official-source synchronization uses main and product changes use master.

| Previous entry | Current entry |
| --- | --- |
| AstrBot update / switch versions | HaulBot update → manual installer instructions |
| Update WebUI separately | Update together with the complete HaulBot app |
| Welcome announcements and sponsors | HaulBot source, downloads and upstream documentation |
| Overview after first account setup | First-use guide; reopen through Settings → Maintenance |

This is an internal macOS arm64 trial. It is not an Apple-notarized public release. See docs/en/use/haulbot.md and docs/zh/use/haulbot.md for installation and data handling.
