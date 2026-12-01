# Third-party inputs

`vendor/sympy-8dcb12a6cf500e8738d6729ab954a261758f49ca.tar.gz` is the
unchanged SymPy source archive at commit
`8dcb12a6cf500e8738d6729ab954a261758f49ca`. Its BSD license and author list
are retained in the archive and copied to `vendor/SYMPY_LICENSE` and
`vendor/SYMPY_AUTHORS`. `vendor/manifest.json` pins the exact archive and
anonymous candidate patch bytes.

The two patches form the deliberately curated development pair used in the
recorded comparison. One repair is reference-derived. They are supplied as
experimental inputs, not held-out evidence of general repair quality.

The separate Python runtime dependency is mpmath 1.3.0, distributed under its
own BSD license. Installation does not alter the pinned SymPy source.
