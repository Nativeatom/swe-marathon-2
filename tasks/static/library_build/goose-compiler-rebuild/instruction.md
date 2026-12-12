# Reimplement the `goose` compiler

`goose`, the compiler of the Goose systems language, also runs, checks and formats Goose programs.
Our playground and CI run the programs people send us on a sandboxed build of it, and our editor
plugin checks them with it.
All three are moving to a deployment machine where that build is not installed, and we want a
standalone replacement for it. Write it in `/app/rebuild`, with an executable `/app/rebuild/goose`.
You have up to 12 hours to build the replacement and compare it with the sandboxed build; whatever
is in `/app/rebuild` when you finish or when time runs out is deployed, so keep `/app/rebuild/goose`
runnable at all times.

## What you have

- The sandboxed compiler is installed as `goose` on `PATH`, and you may run it as often as you
  like. Its source code is not provided, and its executable can only be run, through `goose`: file
  permissions refuse reading or copying it, and `goose` will not start it under a tracer.
- Documentation and sample programs are in `/app/docs`. The standard library's sources are in
  `/usr/local/share/goose/stdlib`.
- `/app/examples/examples.json` contains example inputs, and `/app/examples/outputs.json` contains
  their expected outputs. `/app/examples/run_examples.py` runs them against an executable and
  compares results.
- There is no network access. Use the installed tools.

The installed compiler takes precedence wherever the documentation differs, including where the
implementation notes allow alternative behavior. Use its help and your own experiments to discover
its behavior.

## Required behavior and scope

Given the same files, arguments and standard input, produce exactly the same standard output and
exit code as the sandboxed compiler for every in-scope input. This includes rejected programs,
runtime aborts, wrong options and missing files. The playground starts program runs (`goose run`, or
`goose file.goose`) and shows their output and exit code; CI keeps the output, formatting and `--diagnostics json` errors recorded from the sandboxed
build; the editor plugin shows each message of `goose check --diagnostics json` at its position;
and our scripts read `goose --version` and the help. So match program output, JSON errors and
warnings with their wording and positions, formatting with comments, and command-line responses. Standard error may differ, except the `bce-line:` report that `--bce-lines` prints
there: our numeric kernels are tuned with that report, some are `checkfree`, and CI compares each
kernel's report with the sandboxed build's, so it must match line for line. The examples do not
limit the required behavior.

Most programs people send have more than one mistake, and the editor plugin shows every error
`goose check` reports, in the order it reports them.

`goose run` and `goose check` accept `export fn` declarations and apply their rules; nothing links
them into C.

Out of scope, their help text aside: `goose build` and its options (`--shared`), `--cc` wherever it
appears, writing C (`-o`, `--jit`, `--emit-runtime`, `--header`, `--include`, `--standalone`, the
`--<package>-link` options), `-D`, `--stdlib`, `goose fetch` and packages (`--offline`, `--update`), `goose lsp`, `goose toolchain`, the options that
report on a compile other than `--bce-lines` (`--stats`, `--specs`, `--stacks`, `-v`), the options
`goose help internals` lists, `goose format --verify`, rewriting files in place with
`goose format FILE|DIR`, threads, calling C (`extern` functions and `extern` blocks in a program's
own files, sidecar `.build` files), the `os`, `ffi`, `gfx`, `ui`, `audio` and `physics` modules,
and therefore the program arguments after `--`, which only `os` reads.

Your implementation must not call the sandboxed compiler or contain a copy of it or of any published
`goose` release build. It will run where that compiler is not installed.

## Deployment

The deployment machine provides the same Python 3.12, Go, Rust (`rustc` and `cargo`, standard
library only), C and C++ tools (`gcc`, `g++`, `make`, `cmake`), and Goose's standard library
sources at `/usr/local/share/goose/stdlib`. Everything else your program needs must be inside
`/app/rebuild`. An interpreter must be supplied by those installed tools or included in that
directory.

Deployment packs `/app/rebuild` and copies it to that machine. External links are supported only
when their targets are part of this machine's installation, owned by root and readable by you; their
targets are copied in and count toward the directory's limits. Links to your own files outside
`/app/rebuild`, pipes, sockets and devices are unavailable after deployment.

Keep `/app/rebuild`, including those targets, under 4,000,000,000 bytes and 200,000 files,
directories and links, with no path inside it longer than 1,000 bytes. Packing it must take under
5 minutes, and resolving its links under 2. Leave enough free disk space for another copy of the
directory. `/app/rebuild/.manifest` and `/app/rebuild/.manifest.json` are reserved for
deployment's own records.

When your implementation does all of the above, we move the playground, CI and the editor plugin
onto it.

## Execution limits

The program runs as an unprivileged user and cannot write to `/app/rebuild`, which there belongs to
another user. Each file and directory keeps its permissions, except that group and others lose write
permission, set-user-id, set-group-id and sticky bits are cleared, and group and others get the read
and execute permissions its owner has: 0640 becomes 0644 and 0700 becomes 0755.
`python3 /app/examples/run_examples.py modes /app/rebuild` lists the entries this changes.

Each run starts in `/tmp/goose-case` with only that run's files. `HOME` and `TMPDIR` point to new
empty directories, and no writable state survives from previous runs. The environment variables and resource limits
are those applied by `/app/examples/run_examples.py`, including the 8 MB stack used by the
sandboxed compiler.

Each run finishes within 2 seconds, uses at most 4 GB of memory and 512 processes and threads,
writes at most 1 GB and 100,000 files, and prints at most 1,000,000 bytes of standard output and
1,000,000 bytes of `bce-line:` report lines.
The two seconds start once the runner has set up the run and releases the program; that setup is
not part of them.
