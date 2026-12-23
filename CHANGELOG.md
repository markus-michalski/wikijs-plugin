# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Added
- Nothing yet

### Changed
- Skills name their model by alias (`opus`, `sonnet`, `haiku`) instead of a fixed version, so they follow the current Claude generation. A smoke test rejects fixed model IDs in skill frontmatter

### Deprecated
- Nothing yet

### Removed
- Nothing yet

### Fixed
- Nothing yet

### Security
- Nothing yet

## [2.6.2] - 2026-12-13

### Changed
- `wikijs_create_page`, `wikijs_move_page` (`destinationLocale`) and `wikijs_mark_verified` refuse a locale the wiki does not have (for example `de`, where the German locale is `de-DE`) and name the active locales; nothing is created, moved or recorded then. The same holds for the locales of `localeRelations` in `wikijs_create_page` and `wikijs_update_page`. A locale switched on since the list was read is picked up (the list is re-read once before a refusal). If the wiki's locale list cannot be read, they behave as before; after a failed attempt to read the locale list, `wikijs_mark_verified` does not ask the wiki again for a minute, so marking many pages while it is down stays fast. `wikijs_mark_verified` now reads that list when credentials are configured, so it is no longer strictly local; without credentials it still writes the marker locally (#61)

## [2.6.1] - 2026-12-13

### Fixed
- A page lookup by path with a locale the wiki does not have (for example `de`, where the German locale is `de-DE`) no longer reads like a missing page: the error names the wiki's active locales and the locales in which the page exists. Listing and searching pages, and listing the recycle bin, return a `warning` when they come back empty for such a locale. Every tool description and the locale validation now name `de-DE` as the German locale (#59)
- Tool errors reach the caller with their message instead of only "Error executing tool …" (page not found, refused update, Wiki.js API errors, missing credentials). Errors that are not raised on purpose, such as a `JSONDecodeError`, stay hidden (#59)

## [2.6.0] - 2026-12-11

### Added
- protect large pages from truncated writes and detect concurrent edits (#54)

### Changed
- Epic #50 phase 4: documentation and hygiene (#57)
- keep dependencies current/audited and harden the CI workflow (#42, #43) (#55)
- Bump the pip-all group across 1 directory with 5 updates (#51)
- remove repo-root CLAUDE.md and its references (#53)

### Fixed
- stricter input, transport and file permission rules (#58)
- retry transient API errors, correct description limit, honest smoke tests (#56)

## [2.5.0] - 2026-12-02

### Fixed
- default to opus/high instead of fable/max (#52)

## [2.4.0] - 2026-11-29

### Added
- follow existing page patterns and name exact versions (#39)

## [2.3.0] - 2026-11-29

### Added
- add a slash command for the unattended source check (#38)

## [2.2.0] - 2026-11-28

### Added
- check wiki pages against the source unattended (#37)

## [2.1.1] - 2026-11-13

### Fixed
- render after restore, compact write results, filterable tag list (#36)

## [2.1.0] - 2026-11-13

### Added
- link translations with localeRelations (#33)
- versions, recycle bin, tags, change reason and link rewriting (#32)

### Changed
- theme replaces language and parent links, restore br rule, badges on one line (#35)

### Fixed
- queue a render after content writes (#34)
- send no JSON content type on bodyless requests (#31)

## [2.0.0] - 2026-11-13

### Changed
- feat(client)!: port Wiki.js client from GraphQL (v2) to REST (v3) (#30)

## [1.5.2] - 2026-11-11

### Added
- add DPR 2 screenshot rule with display width for cropped images (#28)

## [1.5.1] - 2026-11-06

### Fixed
- remove width specification for page screenshots to ensure proper display (#26)

## [1.5.0] - 2026-11-04

### Added
- draft-first new docs with screenshot suggestions and release gate (#25)

### Changed
- Dependabot auf monatlichen Rhythmus umstellen (#23)
- Bump the pip-all group across 1 directory with 4 updates (#17)

## [1.4.0] - 2026-10-09

### Added
- report code features the docs never mention (#21)

### Changed
- added worktrees to .gitignore

## [1.3.0] - 2026-10-09

### Added
- verify wiki page claims against the source code (#19) (#20)
- gate wiki publishing on natural-sounding text (#18)

## [1.2.2] - 2026-10-06

### Added
- add mandatory parent link rule for all wiki pages (#16)

## [1.2.1] - 2026-10-05

### Added
- require hub + subpages for all wiki docs (#15)

## [1.2.0] - 2026-10-05

### Added
- add Sylius plugin template (#14)

### Changed
- Bump the pip-all group across 1 directory with 2 updates (#12)
- Bump the pip-all group with 2 updates (#10)
- Bump the pip-all group with 2 updates (#9)
- Bump the pip-all group with 2 updates (#8)
- Bump the pip-all group with 3 updates (#6)
- Bump the actions-all group with 2 updates (#5)

## [1.1.0] - 2026-08-13

### Changed
- feat(update-page)!: guard against accidental full-page wipes (#7)

## [1.0.0] - 2026-08-12

### Added
- track source repo/ref per Wiki.js page write (#2)

### Changed
- BDFL hardening — PolyForm NC 1.0.0, CLA, .github scaffold (#4)
- forbid manual line-wrapping in callout boxes (#3)
- Initial plugin scaffold: wikijs-mcp-server (ported to Python) + docs-wiki skill

### Fixed
- track bin/run-server's executable bit in git

[1.0.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v1.0.0
[1.1.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v1.1.0
[Unreleased]: https://github.com/markus-michalski/wikijs-plugin/compare/v2.6.2...HEAD
[1.2.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v1.2.0
[1.2.1]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v1.2.1
[1.2.2]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v1.2.2
[1.3.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v1.3.0
[1.4.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v1.4.0
[1.5.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v1.5.0
[1.5.1]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v1.5.1
[1.5.2]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v1.5.2
[2.0.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v2.0.0
[2.1.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v2.1.0
[2.1.1]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v2.1.1
[2.2.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v2.2.0
[2.3.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v2.3.0
[2.4.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v2.4.0
[2.5.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v2.5.0
[2.6.0]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v2.6.0
[2.6.1]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v2.6.1
[2.6.2]: https://github.com/markus-michalski/wikijs-plugin/releases/tag/v2.6.2
