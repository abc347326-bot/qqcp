# Quantum Circuits CI badge

Add to your repository `.github/workflows/quantum-circuits.yml`:

```yaml
name: quantum-circuits
on: [push]
permissions:
  contents: write
jobs:
  badge:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: abc347326-bot/qqcp@main
      - run: |
          git config user.name "github-actions[bot]"
          git config user.email "github-actions[bot]@users.noreply.github.com"
          git add README.md quantum-circuits-badge.svg
          git diff --cached --quiet || git commit -m "Update quantum circuit badge"
          git push
```

It scans `**/*.qasm`, measures qubits / depth / gate counts, writes
`quantum-circuits-badge.svg`, and updates the README table between
`<!-- quantum-circuits:start -->` and `<!-- quantum-circuits:end -->`.
No token or network access needed.
