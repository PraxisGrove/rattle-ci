# `rattle-ci`

Shared **GitHub Actions CI/CD & Formal Verification** infrastructure for the [Rattle](https://github.com/anthropics/rattle) (`x86_64-linux`, Bazel `9.3.1`) extended standard-library ecosystem.

## Pipeline Stages (`PraxisGrove/rattle-ci/verify@main`)

1. **Static, Target & Hygiene Audit**: Enforces `SPDX-License-Identifier`, `#![targets("x86_64-linux")]` declarations, Bazel (`MODULE.bazel` / `BUILD.bazel`) rule conformance, and strict repository naming hygiene.
2. **Mechanized Formal Verification (`AnTT` Fast Kernel + `antt-core` Aeneas-Verified Proved Kernel)**:
   - Elaborates and checks each repository's `formal/` Cartesian cubical type theory specifications and theorems via **`antt check`**.
   - Independently re-verifies all emitted `.oantt` core proof terms from scratch (with zero elaborator trust) through **both** kernels (`antt-core --kernel both --hashes`).
3. **Bazel `9.3.1` & `@rattle//bazel:rules.bzl` Graph Verification**: Validates Bzlmod dependency resolution and `rattle_library` / `rattle_test` / `rattle_binary` action-graph construction (`bazel build --nobuild //...`) against `anthropics/rattle`.
4. **Strict Dialect Compilation & Test Execution**: Compiles the transitive Rattle crate DAG under `-D warnings` and executes 100% of unit, property, and RFC/NIST test vectors.

## License

Apache-2.0
