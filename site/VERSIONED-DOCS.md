# Build versioned documentation

The Plain site links to a generated documentation section. It has local
search across selected, complete examples and the headings/excerpts from
the Guide and Reference. An example's version switch keeps its topic; an
older snapshot without a verifiable source displays an unavailable page.
The Reference excerpts are navigation aids, not promises that isolated
sentences are standalone programs. Known runtime limitations can be recorded per topic
and version in the manifest. A compiler check does not establish runtime reliability.

Build into a new directory. The compiler sources, original Guide and
Reference, and every listed example come from the local Git references described in
`docs-versions.json`, not uncommitted files in the working tree:

```sh
python3 tools/version_docs.py site/docs --cache /tmp/plain-doc-build
python3 tools/playground.py --port 8000
```

Choose **Versioned docs** on the home page. Git objects and Cargo
dependencies must already be available locally: the builder does not
reach a registry server or publish anything. It verifies the archive
contents before using a cached source tree. It builds the Rust compiler
from each snapshot and checks each published example with that compiler
and the same snapshot's Python reference, using edition 2026. Any compiler
failure or disagreement aborts the build. Each version's
`verification.json` records its version label, edition, compiler descriptions,
and exact checked source hashes. Copies of the original source and its
adjacent public assets travel with the generated pages.

The builder resolves the development snapshot from HEAD and each numbered
release from a local tag. In a restore without tag references, supply
`--snapshot VERSION=REF` only with an independently verified local revision.
If the tag is present, the override must agree with it. Pass the same
`--repository` and `--snapshot` options to the browser verifier when using
`--build-cache`. The public pages contain version labels and example hashes,
not commit identifiers. Missing examples do not borrow another version's copy.

## Maintainer release procedure

1. Confirm the local release tag and its commit against the intended
   release. Update the manifest with that release tag and add or
   update the example paths or search topics.
2. Build into a new local staging directory and run:

   ```sh
   python3 tools/check_version_docs.py /path/to/staged/docs --chromium /path/to/chromium
   ```

   Open the shipped site and check version selection, search, checked
   source links, and an example that is unavailable in an older release.
   Retain the verification report for each published version.
   Pass `--build-cache /tmp/plain-doc-build` to the verifier to also run
   the exact local Dispatch examples and exercise the assignment in Chromium.
3. With separate publication approval, add the generated tree at
   `docs/` in the site's artifact and deploy through the site's normal
   release process. Keep older version URLs stable. No hosting,
   tag creation, or publication is performed by these tools.
