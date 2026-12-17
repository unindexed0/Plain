<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/readme/plain-dark.png">
    <img alt="Plain — Build full-stack apps in English" src=".github/readme/plain-light.png" width="936">
  </picture>
</h1>

<p align="center">
  <strong>Describe your web app the way you’d brief a coding agent.</strong><br>
  Write the screens, the data, and what happens when someone clicks.<br>
  Those sentences run the pages, the database, and the API.
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/readme/interface-dark.png">
    <img alt="Interface · Screens, forms and charts" src=".github/readme/interface-light.png" width="223" height="53">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/readme/backend-dark.png">
    <img alt="Backend · SQLite and JSON APIs" src=".github/readme/backend-light.png" width="223" height="53">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/readme/tooling-dark.png">
    <img alt="Tooling · Check, explain and run" src=".github/readme/tooling-light.png" width="223" height="53">
  </picture>
</p>

<p align="center">
  <strong><a href="AGENTS.md">Learn to write Plain</a></strong> ·
  <a href="#dispatch">Dispatch demo</a> ·
  <a href="#more-examples">More examples</a> ·
  <a href="#install">Install</a> ·
  <a href="#contribute">Contribute</a> ·
  <a href="site/README.md">Docs &amp; playground</a>
</p>

## Dispatch

Dispatch is a delivery operations console for a local fleet. Dispatchers create jobs, assign couriers by zone, and track each delivery through to completion. The Plain server saves deliveries in SQLite and pushes updates to open boards, including those of read-only observers.

<p align="center">
  <a href=".github/readme/dispatch-board.png"><img alt="Dispatch board with four status counts and the active deliveries, including customer, zone, time window, courier, and status" src=".github/readme/dispatch-board.png" width="936"></a>
</p>

### Assigning a courier in Plain

This excerpt defines who can assign a courier, where the delivery is stored, and what happens when the dispatcher clicks **Assign courier**. The server checks the zone and current status before saving. [Full Dispatch source](examples/apps/dispatch.eng)

```plain
the app is called "Dispatch".

the app has accounts with the roles "dispatcher" and "observer".
only someone whose role is "dispatcher" can tap "Assign courier".

a delivery has a reference, a customer, a zone, a time window, parcels (number), a courier and a status.
the app keeps deliveries in the database "dispatch.db".

when someone taps "Assign courier"
  set selected to their central.
  if the zone of delivery is "North", set selected to their north.
  if the zone of delivery is "South", set selected to their south.
  set matches to every candidate in drivers where the name of candidate is selected and
    the zone of candidate is the zone of delivery.
  if the status of delivery is "Unassigned" and matches is not empty
    set the courier of delivery to selected.
    set the status of delivery to "Assigned".
    show a popup "Courier assigned".
  otherwise
    show a popup "This delivery must be unassigned and the courier must cover its zone.".
  that's all.
that's all.
```

<p align="center">
  <a href=".github/readme/dispatch-delivery.png"><img alt="Dispatch delivery detail for Fable Pharmacy with its time window, parcel count, and courier assignment form" src=".github/readme/dispatch-delivery.png" width="936"></a>
</p>

### Run Dispatch

On Linux or macOS, install Plain below, then clone the project with GitHub’s **Code** menu. Run the example from the root of the checkout.

```bash
plain run examples/apps/dispatch.eng
```

Create an account on a fresh database to become the dispatcher. Open **New delivery**, fill in the job, then open it from the board and assign a courier. Later sign-ups get the observer role. [Open Dispatch](http://localhost:8080)

To measure a local readiness-aware 1 to 3 to 1 rollout with real PostgreSQL and
native binaries, see the [Dispatch scaling rehearsal](LOCAL-SCALEOUT.md).

Plain uses defined English sentence patterns. Use `plain check` to check a draft and `plain explain` to see how the compiler interprets each sentence. [Writing guide](AGENTS.md)

## More examples

**Budget** calculates December spending from a shared SQLite ledger. **Habits** tracks progress and saves changes for each visitor.

<p align="center">
  <img alt="Budget on mobile at left and the Habits desktop dashboard at right" src=".github/readme/budget-habits.png" width="860">
</p>

[Budget source](examples/apps/budget.eng) · [Full mobile screenshot](.github/readme/budget-mobile.png) · [Habits source](examples/apps/habits.eng) · [Full desktop screenshot](.github/readme/habits.png)

## Install

Open **Releases** on GitHub and copy the install command from the latest release notes. It supports **Linux and macOS** (x86‑64 or ARM64) and **Windows x64** with Git Bash. The notes also include a PowerShell command for Windows. The release includes a C compiler and garbage collector.

Open a new terminal and run `plain --version`. The web app runtime is available on Linux and macOS. The native Windows release supports command-line programs. [Platform support](SPEC.md#121-other-platforms)

<details>
<summary>Update Plain or build from source</summary>

On Linux and macOS, release installations that include the updater can run `plain update`. If your version predates the command, repeat the install command after a release that includes it is published. `plain run` and `plain check` can show a release notice at most once every 24 hours. Set `PLAIN_NO_UPDATE_CHECK=1` to disable it. On Windows, rerun the installer to update.

For the source build, install Rust. For native programs also install Clang, LLD, and Boehm GC. On Ubuntu or Debian use `sudo apt install clang lld libgc-dev`. On macOS install the Xcode command-line tools and `brew install bdw-gc`, then set `CPATH="$(brew --prefix)/include"` and `LIBRARY_PATH="$(brew --prefix)/lib"`.

From the root of the checkout, run:

```bash
cargo install --locked --path compiler-rs
```

See [other build targets](SPEC.md#121-other-platforms).

</details>

## What you can build

| Use case | Start with | What it demonstrates |
| --- | --- | --- |
| Web app | [Dispatch](examples/apps/dispatch.eng) or [Stratus](examples/apps/stratus.eng) | Live dashboards, record workflows, SQLite, and account roles |
| Website or API | [Notes](examples/web/notes.eng) or [Shards API](examples/apps/api.eng) | HTTP routes, SQLite, templates, and generated OpenAPI docs |
| Command-line tool | [Word count](examples/wordcount.eng) or [Library](examples/library.eng) | Arguments, files, records, sorting, and filtering |

The language also includes [exact money](examples/money.eng), [date and time conversions](examples/dates.eng), [parallel work](examples/parallel.eng), and [calls into C and Python](examples/bridge.eng). Browse the [examples](examples/) or jump to the [app reference](SPEC.md#974-apps).

<details>
<summary>Studio scheduling demo</summary>

**Studio** shows class availability and lets visitors book a spot. Each booking updates the availability shown to other visitors.

<p align="center">
  <a href=".github/readme/studio.png"><img alt="Studio class schedule with four classes labeled Open, Few spots, or Full" src=".github/readme/studio.png" width="868"></a>
</p>

[Studio source](examples/apps/studio.eng)

</details>

## Tools

| Command | Use it to |
| --- | --- |
| `plain run FILE` / `plain build FILE -o OUT` | Run a program or keep its native executable |
| `plain check FILE [--json]` | Check syntax, types, and app wiring |
| `plain explain FILE` / `plain fmt FILE` | Inspect the compiler’s reading or format the source |
| `plain test FILE` / `plain debug FILE` | Run app scenarios or step through a native program |
| `plain deploy FILE user@host` | Deploy a site as a systemd service |
| `plain get FILE` / `plain update` | Resolve project packages or update Plain itself |

Use [the VS Code extension](editors/vscode/) and `plain lsp` for highlighting, diagnostics, and completion. `plain mcp` gives agents access to checking, explaining, running, and the [Plain writing guide](AGENTS.md). See the [full command reference](SPEC.md#12-tools).

[The Neovim package](editors/neovim/) also provides highlighting, diagnostics, and completion.

## Documentation

- [Writing guide](AGENTS.md) and [language reference](SPEC.md) cover the syntax and behavior.
- [Compiler blueprint](BLUEPRINT.md) covers the implementation and roadmap.
- Run the documentation site locally for the guide, reference, and browser playground. [Site setup](site/README.md)
- Find packages and performance comparisons in the [package registry](registry/README.md) and [benchmarks](bench/README.md).

## Contribute

Share a sentence the compiler should understand, contribute a runnable Plain app, or pick up a compiler issue. Fork the repo to open a pull request from your own branch. [Contribution guide](CONTRIBUTING.md)

## License

Choose [MIT](LICENSE-MIT) or [Apache 2.0](LICENSE-APACHE).
