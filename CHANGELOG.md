# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Added
- `bin/doc-check`: unattended source check. `plan` lists pages that need a check without using
  tokens; `run` has two independent read-only `claude -p` runs check them (a third judges their
  findings), records pages both runs pass without any finding as verified and writes reports to
  `~/.wikijs-plugin/reports/`. A new run continues where the last one stopped. It never changes a
  wiki page. The checkout folder can be set with `DOC_CHECK_PROJECTS_ROOT`

### Changed
- `docs-wiki` and `source-check` document only what users configure, call or deliberately
  customise. Internals do not count as undocumented, and wrong claims about them are removed
- `docs-wiki` updates and quality upgrades read the latest `doc-check` report of the project and
  fix the findings that still apply
- OXID, Shopware and osTicket templates have an optional `extending` subpage for extension points
  meant for third parties
- `wikijs_get_verified_refs` no longer returns a page for which `doc-check` found a deviation
  after its last verification

### Deprecated
- Nothing yet

### Removed
- The standard subpage `technical`. For a project that still has one, `docs-wiki` proposes at the
  next update to delete it and does so only with consent

### Fixed
- Nothing yet

### Security
- Nothing yet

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
[Unreleased]: https://github.com/markus-michalski/wikijs-plugin/compare/v2.1.1...HEAD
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
