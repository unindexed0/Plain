# Local API integration fixture (11.02 precursor)

From the repository root, with a release build of Plain and native curl support:

```sh
PLAIN_TEST_BINARY=compiler-rs/target/release/plain python3 -m unittest discover -s tests -p test_local_api.py
```

Without PLAIN_TEST_BINARY this checks only the Python CLI. The fixture
replaces PORT with an ephemeral IPv4 loopback port. Each invocation gets a
new temporary SQLite database, a fresh server and a copy of the library.
There is no externally configurable URL, credential, proxy or redirect.
The generated Plain file uses existing screenless expectations to check an
empty initial result, the POST receipt and the stored score. The library
supplies that score. A negative case expects 8 instead of 9 on line 11.

The **Python harness** checks exact response bytes, HTTP statuses, selected
headers and GET/POST/GET order, not the Plain language or its HTTP client.
This does not add response metadata expressions, arbitrary service mocking,
or automatic database isolation for user-written test suites.
