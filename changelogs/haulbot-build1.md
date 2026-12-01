# HaulBot Build 1 — 2026-12-01

HaulBot is HAULGO LOGISTICS' branded AstrBot distribution. Core compatibility remains 4.30.0-beta.2.

- Replaced application branding in login, navigation, ChatUI and About. Original source copyright and license files remain in the distribution.
- Changed product updates to full, manually installed HaulBot packages. Removed online Core/WebUI replacement and official announcement/sponsorship UI.
- Packaged data defaults to ~/.haulbot. Upstream usage metrics are disabled for new installations and managed Desktop backends.
- Locally built Dashboard assets include the matching Core version marker. Technical plugin APIs, authentication and bundle integrity checks remain in place.
- Settings → About shows the HaulBot identity, maintainer, version and build. Removed resource cards, source/feedback buttons and official documentation, FAQ and GitHub entries from the product UI.
- Replaced brand icons with the supplied square ICO. Installed plugin cards, market cards and detail pages contain logos without stretching or cropping; built-in plugin display metadata uses HaulBot while technical IDs remain unchanged.
- Integrated upstream first-use setup and the macOS toolbar inset. The guide uses HaulBot branding; existing accounts can reopen it through Settings → Maintenance → Reopen setup. Core official-source synchronization uses main and product changes use master.

- Removed upstream sponsorship grouping and promotional explanations from the model source selector; provider choices and API configuration remain available.
- Replaced the shared first-use notice in all four languages with HaulBot setup instructions.

| Previous entry | Current entry |
| --- | --- |
| AstrBot update / switch versions | HaulBot update → manual installer instructions |
| Update WebUI separately | Update together with the complete HaulBot app |
| Overview resource cards and official external entries | Removed; setup, status and changelog remain |
| Overview after first account setup | First-use guide; reopen through Settings → Maintenance |

This is an internal macOS arm64 trial. It is not an Apple-notarized public release. See docs/en/use/haulbot.md and docs/zh/use/haulbot.md for installation and data handling.
