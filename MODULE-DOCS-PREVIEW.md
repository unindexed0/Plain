# Local module documentation preview

From the repository root, use a trusted, standalone explicit module (SPEC section 7):

    python3 -m tools.module_docs examples/module_exports/math.eng 1.0.0 > math-1.0.0.json

The version is a caller-supplied numeric X.Y.Z label, not a registry lookup. Keep
one file per version; compare its sha256 to the exact module bytes before using
examples. Only exported prefix functions are listed. The checker supplies the
parameter and return descriptions. A generic function without a concrete
signature is unsupported. No command exports or dependencies are supported.

Contiguous comments immediately above a definition supply the description.
Each Example line is a separate caller snippet, checked but not run by the tool:

    use export score.
    # Add a point.
    Note: Example: say score of 41.
    to find score of a number, give back the number plus 1.

Save the example from the JSON alongside the original module as main.eng.
Running plain run main.eng prints 42. Calling a private function instead
fails generation. Review public comments before distributing any output.
Run python3 -m unittest discover tests -p test_module_docs.py to verify.
Set PLAIN_BIN to the absolute Rust executable path for additional CLI checks.
