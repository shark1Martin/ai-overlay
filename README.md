# AI Overlay

A Windows AI assistant overlay built with Tauri 2 + React that floats above all applications. Press **Ctrl+Space** to toggle the overlay, which captures screen context and provides AI-powered responses.

## Features

- Always-on-top transparent overlay panel
- Global hotkey (Ctrl+Space) to show/hide
- Screen context capture via Windows UI Automation
- Streaming AI responses (OpenAI GPT-4o)
- Glassmorphism UI with drag support
- System tray with quick controls

## Prerequisites

- [Rust](https://rustup.rs/) (1.70+)
- [Node.js](https://nodejs.org/) (18+)
- Windows 10/11

## Setup

```bash
npm install
```

Set your OpenAI API key in the overlay settings panel (gear icon).

## Development

```bash
npm run tauri dev
```

## Build

```bash
npm run tauri build
```

The installer will be in `src-tauri/target/release/bundle/`.
