@echo off
rem Runs Disk Cleaner from source (a debug build). Needs Rust: https://rustup.rs
cd /d "%~dp0"
cargo run --manifest-path src-tauri\Cargo.toml -- %*
