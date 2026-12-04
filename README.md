<p align="center">
  <img src="docs/banner.svg" width="400" alt="litquery">
</p>

<p align="center">
  <a href="#install">Install</a> /
  <a href="#sources">Sources</a> /
  <a href="#how-it-works">How it works</a> /
  <a href="docs/reference.md">Reference</a>
</p>

A local MCP server and command-line tool for literature searches, quick or systematic, that:

- Searches Scopus, Web of Science, IEEE Xplore, Semantic Scholar, OpenAlex and CORE with one search string
- Keeps the records and a log of every search in a folder on your computer
- Removes duplicates, fills in missing abstracts and exports RIS, BibTeX or CSV

<p align="center">
  <picture>
    <source media="(max-width: 767px)" srcset="docs/translation-narrow.svg">
    <img src="docs/translation.svg" alt="The search string &quot;digital twin&quot; AND (warehouse OR logistics) and, below it, the query litquery sends to each of six databases. The three search terms are highlighted in every query. The table below lists the queries as text.">
  </picture>
</p>

You write the search string once. Every answer shows the query each database received, with a note where a database could not do exactly what the string asks.

<details>
<summary>The six queries as text</summary>

| Database | Query sent | Where it differs from the string |
| --- | --- | --- |
| Scopus | `TITLE-ABS-KEY("digital twin" AND (warehouse OR logistics))` | no difference |
| Web of Science | `TS=("digital twin" AND (warehouse OR logistics))` | also searches Keywords Plus |
| IEEE Xplore | `("digital twin" AND (warehouse OR logistics))` | searches all metadata fields |
| Semantic Scholar | `"digital twin" + (warehouse \| logistics)` | title and abstract only |
| OpenAlex | `title_abstract_keywords.search:("digital twin" AND (warehouse OR logistics))` | matches word stems |
| CORE | `(title:"digital twin" OR abstract:"digital twin") AND ((title:warehouse OR abstract:warehouse) OR (title:logistics OR abstract:logistics))` | title and abstract only |

</details>

## Sources

Scopus, Web of Science and IEEE Xplore are the main databases and need your own API key. Semantic Scholar, OpenAlex and CORE are open indexes that also work without one.

| Source | API key | Abstracts | Good to know |
| --- | --- | --- | --- |
| Scopus | required | on campus, VPN or with an institutional token | weekly allowance |
| Web of Science | required | none | needs the Starter API |
| IEEE Xplore | required | yes | about 200 calls a day |
| Semantic Scholar | optional | most records | title and abstract only |
| OpenAlex | optional | most records | matches word stems |
| CORE | optional | some records | no NOT, no wildcards |

litquery also asks Crossref for missing abstracts by DOI. ACM Digital Library and Google Scholar have no API. Export RIS or BibTeX from the website (for Google Scholar through Publish or Perish) and add the file with `import_file`.

## Install

You need Python 3.11 or newer.

```
git clone https://github.com/sanketkute/litquery
cd litquery
python -m venv .venv
.venv\Scripts\pip install -e .
```

On macOS and Linux the programs are in `.venv/bin` instead of `.venv\Scripts`.

Store your API keys. The prompt hides what you paste, Enter skips a key, and the keys go into the credential store of your operating system.

```
.venv\Scripts\litquery keys setup
```

Add the server to Claude Code with the full path of `litquery-mcp`:

```
claude mcp add -s user litquery -- C:\path\to\litquery\.venv\Scripts\litquery-mcp.exe
```

<details>
<summary>Claude Desktop, Cursor and other clients</summary>

Clients that read an `mcpServers` block take this entry:

```json
{
  "mcpServers": {
    "litquery": {
      "command": "C:\\path\\to\\litquery\\.venv\\Scripts\\litquery-mcp.exe"
    }
  }
}
```

</details>

Then ask, for example:

> Create a review in D:\reviews\warehouse-twins. Count the hits for "digital twin" AND (warehouse OR logistics) from 2015 on in the main databases and show me five records from Scopus.

## How it works

<p align="center">
  <picture>
    <source media="(max-width: 767px)" srcset="docs/how-it-works-narrow.svg">
    <img src="docs/how-it-works.svg" alt="A search drawn as a line with five stops: count, run_search, dedupe, fill_abstracts and export. Between run_search and dedupe the line splits into six tracks, one for each database. A box below names what the review folder keeps: raw replies, the record database with the search log, and the exported files.">
  </picture>
</p>

- `count` asks each database how many records match and downloads nothing, so you can work on the search string without using up an API allowance.
- `run_search` downloads every record and keeps each reply as it arrived. If a download stops at a time limit or a refusal, you can resume it from the page where it stopped.
- `dedupe` treats records with the same DOI as one work. Without a DOI it needs the same or nearly the same title, a shared author and publication years at most one apart, and it lists the pairs it is unsure about for you to decide.
- `search_log` writes every run with its date, the exact query sent and the counts as Markdown and CSV for the methods section of a review.

The [reference](docs/reference.md) lists all twelve tools, the syntax of search strings, the keys and the options.

## Limits

- This is version 0.1. Semantic Scholar, OpenAlex, CORE and Crossref are checked against the live services. Scopus, Web of Science and IEEE Xplore pass their tests against simulated replies and have not yet run with real keys.
- So far litquery has been developed and tested only on Windows.
- litquery does not screen records or fetch full texts. Export to Rayyan, ASReview, Covidence or Zotero for that.
- `fill_abstracts` finds many of the abstracts that Scopus and Web of Science leave out, but some stay missing.
- The terms of each provider apply to the records you download, for example on how long you may keep them and whether you may share them.

## Security

- litquery reads a key from the credential store or the environment at the moment it makes a request. No tool returns a key, and litquery removes keys from error messages and from the replies it saves.
- The server talks to its client over standard input and output and opens no network port.
- Requests go only to the seven services named above, and litquery sends no telemetry.

## License

litquery is released under the [MIT license](LICENSE).
