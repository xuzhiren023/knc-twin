# Security

knc-twin runs locally. It opens no network connection and needs no credentials, so none belong in
an input file or in an issue.

## What to know before you use a file from somebody else

- Kernel files and manifests can name other files. The twin reads them with your rights, and an
  exported native bundle contains copies of them.
- `prepare-native` writes assembly and C generated from the input. Read `kernel.S` before you build
  or run a bundle, its host check included.
- `--objdump` and `KNC_OBJDUMP` name a program that the twin starts.

## Reporting a problem

Use "Report a vulnerability" in the Security tab of this repository if it is shown. Otherwise open
an issue that says a security problem exists, without the details, and wait for an answer. The
latest release is the supported one.
