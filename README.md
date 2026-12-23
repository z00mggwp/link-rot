> **Note:** This project is no longer actively developed. The code and releases stay available.

# link-rot

[![CI](https://github.com/z00mggwp/link-rot/actions/workflows/ci.yml/badge.svg)](https://github.com/z00mggwp/link-rot/actions/workflows/ci.yml)

**Find the broken links in your README and docs before your readers do.**

```sh
pip install git+https://github.com/z00mggwp/link-rot

link-rot            # files, images and #anchors: instant, works offline
link-rot --web      # web links too
```

```
README.md:14: docs/Setup.md  (the name is "setup.md"; this breaks on Linux and GitHub)
README.md:52: #instalation  (no heading "#instalation"; did you mean "#installation"?)
docs/api.md:9: https://example.com/old  (HTTP 404)
38 links checked, 3 broken
```

- Links to files, images, headings in the same or another file, `[text][name]` references and HTML tags
- Headings are matched the way GitHub makes them, including repeated headings and non-English letters
- A missing Markdown heading gets a suggestion when its target file has a similar anchor
- Notices wrong upper and lower case, which works on Windows and macOS and then fails on GitHub
- Skips code blocks, so your examples are left alone
- **Few false alarms on the web:** only 404, 410, server errors and dead addresses count. Sites that refuse robots (403, 429) are not reported

## GitHub Action

```yaml
- uses: actions/checkout@v4
- uses: z00mggwp/link-rot@v0.1.0
  with:
    args: '. --web --ignore https://localhost*'
```

Broken links are marked on the lines of the pull request.

## JSON output

Run `link-rot --json README.md` to write one JSON object to stdout:

```json
{
  "checked": 2,
  "web": false,
  "broken": [
    {"file": "README.md", "line": 3, "url": "missing.md", "reason": "file not found"}
  ]
}
```

`checked` is the same count as in the text summary. It includes web links even
when `web` is false (no `--web`). Line numbers start at 1. The exit code is 0
when `broken` is empty and 1 otherwise. With `--json`, GitHub annotations
(`--github` or `GITHUB_ACTIONS=true`) go to stderr, so stdout stays valid JSON.

## Options

- `--ignore "https://intranet.*"`: skip matching links (repeat for more)
- `--root docs`: folder that links starting with `/` refer to
- `--timeout 30`: seconds to wait for a web page

Python 3.10+, no dependencies.

## License

MIT
