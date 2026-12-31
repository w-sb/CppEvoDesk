# Security and privacy

Run CppEvoDesk only on projects you trust. The task engine copies the project and checks changed paths. A working directory is **not a sandbox**. Build and test commands run with your account's access and can touch files, invoke tools or use the network. External programs, symlinks and absolute paths can bypass working-directory boundaries. Use a disposable machine for unfamiliar code.

* Keep human approval on. Verify compiler flags, project scripts, modified files and test outputs. Back up your project before writing changes.
* Never share the app data directory, project snapshots, database, terminal logs or GGUF without separate review. Do not paste tokens into task descriptions.
* Model files are untrusted input. Use a reputable source and a digest obtained independently. Local pinning can detect a changed file only while the pin and application are trusted.
* No HTTP provider is configured. For strict offline operation isolate the entire host, including the compiler and build scripts.
* If a flaw could expose private data, use GitHub's private vulnerability reporting if enabled. Otherwise open a minimal contact request without details. Never attach a real project, secret or executable to a public issue.
