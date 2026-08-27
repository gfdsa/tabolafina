# Tabolafina

Tabolafina is a personal, read-only command-line tool that retrieves its owner's account balances and transaction history through Enable Banking.

It does not initiate payments or provide financial advice.

## Setup

The private key is kept outside this repository. Install the CLI, then point it at the
PEM file downloaded during application registration:

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/tabolafina configure \
  --app-id 258b12e6-dfaa-4f05-9bdc-5cd7c074c5bb \
  --key-path ../258b12e6-dfaa-4f05-9bdc-5cd7c074c5bb.pem
```

To link an account for use by the CLI, first find its exact Enable Banking name:

```bash
.venv/bin/tabolafina banks --country IT
.venv/bin/tabolafina authorize --bank "EXACT BANK NAME" --country IT --alias bbva
```

Complete bank consent in the browser. It returns to `https://localhost:8765/callback`.
Copy the complete URL from the browser address bar—even if the local page cannot
load—and exchange it for a session:

```bash
.venv/bin/tabolafina complete --alias bbva --redirect-url 'PASTE_REDIRECT_URL_HERE'
.venv/bin/tabolafina snapshot --all > snapshot.json
```

Run `authorize` and `complete` again with a different alias for each additional
linked bank account. `snapshot --all` combines every saved session; add
`--no-transactions` when agents need balances only. The snapshot command is read-only.

* [Privacy notice](PRIVACY.md)
* [Terms of use](TERMS.md)
