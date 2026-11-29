# osTicket Plugin - Wiki.js Dokumentation

## Wiki.js Metadaten

- **Pfad-Pattern:** `osticket/{plugin-name}` (z.B. `osticket/api-endpoints`)
- **Pflicht-Tags DE:** `osticket`, `plugin`, `{plugin-thema}`
- **Pflicht-Tags EN:** `osticket`, `plugin`, `{plugin-topic}`
- **Plattform-Agent:** `osticket-development:osticket-pro`

## Badge-Vorlage

```markdown
[![GitHub](https://img.shields.io/badge/GitHub-osticket--{REPO_NAME}-blue?logo=github)](https://github.com/markus-michalski/osticket-{REPO_NAME}) [![CI](https://github.com/markus-michalski/osticket-{REPO_NAME}/actions/workflows/ci.yml/badge.svg)](https://github.com/markus-michalski/osticket-{REPO_NAME}/actions) [![License](https://img.shields.io/badge/license-GPL%20v2-blue.svg)](https://github.com/markus-michalski/osticket-{REPO_NAME}/blob/main/LICENSE) [![osTicket](https://img.shields.io/badge/osTicket-{OSTICKET_BADGE}-green.svg)](https://osticket.com) [![PHP](https://img.shields.io/badge/PHP-{PHP_BADGE}-777BB4.svg?logo=php)](https://www.php.net/)
```

## Seiten-Struktur (Sektionen in dieser Reihenfolge)

Die Sektionen unten sind nicht eine Seite, sondern werden nach der Regel "Hub + Unterseiten"
(siehe DOCS_COMMON.md) auf Hub und Unterseiten verteilt. Die Nummern bleiben die Reihenfolge
innerhalb ihrer Seite. Eine Unterseite wird nur angelegt, wenn es dazu Inhalt gibt.

| Seite | Pfad | Sektionen |
|-------|------|-----------|
| Hub | `osticket/{plugin}` | 1, 3, 4, 5, 6, 12, 13 (kurz, mit Dokumentations-Tabelle) |
| Installation | `.../installation` | 7 |
| Konfiguration | `.../configuration` | 8 |
| Verwendung | `.../usage` | 9 |
| Fehlerbehebung | `.../troubleshooting` | 10, 11 |
| Erweiterbarkeit | `.../extending` | 14 (nur wenn vorhanden) |

Sektion "Inhaltsverzeichnis (manuell)" entfaellt, sie wird durch die Dokumentations-Tabelle auf dem Hub ersetzt.


### 1. Titel + Badges (in einer Zeile)

### 2. Inhaltsverzeichnis (manuell)

### 3. Ueberblick
- 2-3 Absaetze: Was, fuer wen, warum
- Problem/Loesung Darstellung mit Callout Box:

```markdown
> **Ohne dieses Plugin:** [Problem-Beschreibung]
{.is-danger}

> **Mit diesem Plugin:** [Loesung-Beschreibung]
{.is-success}
```

### 4. Hauptfunktionen
- Feature-Liste mit Checkmarks im Fliesstext
- "Keine Core-Modifikationen" IMMER erwaehnen

### 5. Anwendungsfaelle
- 3-5 konkrete Use Cases mit Beschreibung

### 6. Systemanforderungen
- IMMER als Tabelle: Anforderung | Version | Hinweise
- osTicket und PHP mit allen unterstuetzten Versionen, Herkunft und Schreibweise:
  "Unterstuetzte Versionen" in DOCS_COMMON.md
- Optionale Abhaengigkeiten separat

### 7. Installation

:::block-tabs
::block-tab{label="ZIP Download (Empfohlen)"}
::

::block-tab{label="Git Clone"}
::

::block-tab{label="Composer (falls verfuegbar)"}
Danach: Plugin aktivieren (Admin Panel → Verwalten → Plugins)
::
:::

### 8. Konfiguration
- Settings als Tabelle: Einstellung | Beschreibung | Standard | Wann nutzen
- Oder: "Das Plugin benoetigt keine Konfiguration"

### 9. Verwendung
- Plugin-spezifisch (Toolbar Buttons, Admin Interface, API, etc.)

### 10. Fehlerbehebung
- Mindestens 3 Probleme
- IMMER dieses Pattern:

```markdown
### Problem: [Titel]

**Symptome:**
- Symptom 1
- Symptom 2

**Pruefung:**
1. Check 1
2. Check 2

**Loesung:**
[Loesung mit Code-Beispiel wenn moeglich]
```

### 11. FAQ
- Gruppiert: Allgemein, Kompatibilitaet, Erweitert
- Q/A Format

### 12. Lizenz
- GPL v2 (Standard fuer osTicket Plugins)

### 13. Support
- GitHub Issue Tracker Link
- "Beim Melden angeben:" Liste

### 14. Erweiterbarkeit (nur wenn fuer Dritte vorgesehen)
- Signals, die das Plugin selbst ausloest: Name, Zeitpunkt, Daten
- Variablen, die zum Anpassen eigener Vorlagen gedacht sind


## Mermaid-Diagramm-Vorlage

Ablauf aus Anwendersicht:

````markdown
::block-diagram
```mermaid
graph TD
    A["User Action"] --> B{"Plugin Active?"}
    B -->|No| C["Default Behaviour"]
    B -->|Yes| D["Plugin Behaviour"]
```
::
````

Fuer Plugins mit API:

````markdown
::block-diagram
```mermaid
sequenceDiagram
    participant C as Client
    participant A as osTicket API

    C->>A: POST /api/tickets.json
    A-->>C: 201 JSON Response
```
::
````

## Agent-Einsatz fuer osTicket

1. **docs-architect** → README.md, plugin.php, config.php, Signal-Handler analysieren
2. **mermaid-expert** → Ablauf-Diagramm aus Anwendersicht, ggf. API-Sequenzdiagramm
3. **tutorial-engineer** → Installation als Tabs, Use-Case-basierte Anleitungen
4. **api-documenter** → Nur falls Plugin API-Endpunkte bereitstellt
5. **reference-builder** → Admin-Settings-Tabelle
