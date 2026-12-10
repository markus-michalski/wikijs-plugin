# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Added
- `WIKIJS_ALLOW_HTTP=1` allows a wiki that is only reachable over `http` (see Changed)
- `wikijs_get_page` gains a `full` parameter (by id or path) for the complete content of a large page, and truncated reads now carry a `truncated` flag and `originalLength` (#40)
- `wikijs_update_page` gains an optional `expectedUpdatedAt` concurrency guard: pass the `updatedAt` you read and the update is refused if the page changed since, or if the page returns no `updatedAt` to compare (#41)
- CI audits the runtime dependencies with `pip-audit` in its own non-required job, so a new advisory cannot block unrelated merges (#42)
- CI also runs on Python 3.13 besides 3.11, and runs `claude plugin validate` (#43)

### Changed
- **Breaking: `WIKIJS_API_URL` must use `https`, because every request carries the token.** `http` still works for `localhost`. For another `http` address add `WIKIJS_ALLOW_HTTP=1`; until then the MCP server does not start
- **`doc-check` no longer verifies a page on its own the first time.** The report lists it as waiting for confirmation, and the `doc-check` skill asks you before marking it
- Without `~/.wikijs-plugin/.env`, only the `.env` in the server directory is read, no longer one in a parent directory
- `sourceRepo` accepts letters, digits and `_ . -`; `sourceRef` also `/ +`; neither may start with `-`. Older entries with other characters are ignored: a page with such a ref gets a full check, and a page with only such a repository name has to be published again with a valid `sourceRepo`
- On Linux and macOS `~/.wikijs-plugin`, its `.env`, history database and reports are readable by your user only
- The headless `doc-check` call loads no setting files, and its source clone contains links as plain files
- Report texts quoted from pages and code are kept on one line and shortened
- `docs-wiki` checks image URLs before calling `curl`, requests them over `https` (except on an `http`-only wiki) and follows at most three redirects
- For pages over the read limit, `wikijs_update_page` now refuses a shorter rewrite that no longer contains the page's last 200 characters unless `confirmContentShrink` is set (#40)
- `httpx` and `python-dotenv` now have an upper major bound in `requirements.txt`, so the eager setup upgrade stays within a tested major (#42)
- The `doc-check` plan no longer runs a full draft search for every chunk of the page listing, which saves a request per 200 pages on a large wiki. Internally the page check was split into smaller steps, the tools share one page lookup, and the plugin's `.mcp.json` no longer overrides `CLAUDE_PLUGIN_ROOT` with a fixed path that nothing read (#47)
- `/wikijs-plugin:setup` now syncs dependencies with an eager upgrade (`--upgrade --upgrade-strategy eager`), so re-running it refreshes already-installed indirect dependencies; run setup again after updating the plugin (#42)

### Deprecated
- Nothing yet

### Removed
- Nothing yet

### Fixed
- Large pages are no longer cut off when written back: a truncated read is refused on write, the content-shrink guard compares against the page's untruncated length and, for pages over the read limit, also refuses a shorter rewrite that lost the page's ending, and a truncated version flags that it cannot be rolled back through the tools (#40)
- A short outage of the wiki no longer aborts a long `doc-check` run. Reads are retried on a timeout and on HTTP 429, 502, 503 and 504, a refused connection is retried for every request, and moving or deleting a page is retried only on 429 and 503, where the wiki did not process it. A server-sent `Retry-After` is honoured, otherwise the wait doubles from half a second, never beyond 30 seconds. `doc-check` retries up to three times, the wiki tools in a chat once, so a tool call does not block for minutes. Creating, updating, restoring and rendering a page are never repeated (#44)
- A page that cannot be read no longer aborts a whole `doc-check` plan or project: it is reported as not readable and the run continues. A rejected login (HTTP 401) or a wiki that does not answer for any page (connection refused or dropped, or still HTTP 429, 502 or 503 after the retries) still stops it, because it concerns every page; a page that answers 403 or 504 or times out while being read only blocks itself. A state entry that is missing data is treated as outdated instead of crashing the run (#44)
- A non-JSON answer from Wiki.js (for example a proxy login or maintenance page with HTTP 200) now raises an error that names the HTTP status and content type (#44)
- A page description is now limited to 255 characters, the size of the Wiki.js 3 database column, instead of 500. A longer one is refused with a clear message before the request instead of failing on publish with a database error; the tool descriptions state the same limit (#45)
- A locale or page path followed by a line break (for example `en` plus a newline) is now rejected instead of accepted (#45)

### Security
- CI workflow hardened: least-privilege `permissions: contents: read`, third-party actions pinned to commit SHAs (kept current by Dependabot), and checkout no longer persists the `GITHUB_TOKEN` (#43)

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
[Unreleased]: https://github.com/markus-michalski/wikijs-plugin/compare/v2.5.0...HEAD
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
