#!/usr/bin/env python3
import os
import sys
import re
import socket
import datetime
import shutil
import tarfile
import traceback
from pathlib import Path
from textual import on, work
from textual.app import App, ComposeResult
from textual.widgets import Header, Footer, Button, Input, Log, Label
from textual.containers import Vertical

class MacBackupApp(App):
    """
    An enterprise-grade macOS backup TUI tool using Textual.
    Handles unreadable files gracefully, implements safe fallbacks
    for network storage targets (NAS), and features dynamic thread-safe logging.
    """
    
    CSS = """
    Screen {
        align: center middle;
        background: $surface;
    }
    
    #main-container {
        width: 85%;
        height: 85%;
        border: solid $primary;
        padding: 1 2;
        background: $panel;
    }
    
    .section-title {
        text-style: bold;
        margin-top: 1;
        color: $accent;
    }
    
    Input {
        margin-bottom: 1;
        border: tall $background;
    }
    
    Button {
        width: 100%;
        margin-top: 1;
        margin-bottom: 1;
    }
    
    Log {
        height: 1fr;
        border: solid $primary;
        background: $surface;
        margin-top: 1;
    }
    """

    BINDINGS = [
        ("q", "quit", "Quit Tool"),
        ("b", "start_backup", "Trigger Backup")
    ]

    def __init__(self, source_dirs=None):
        super().__init__()
        self.source_dirs = source_dirs or []
        
        # Core naming requirements
        self.short_hostname = socket.gethostname().split('.')[0]
        self.current_date = datetime.datetime.now().strftime("%Y-%m-%d")
        self.archive_name = f"{self.short_hostname}_{self.current_date}.tar.xz"
        
        # Setup persistent external log file path in the script's directory
        self.log_file_path = Path(__file__).parent / "backup_tool.log"

    def write_to_log(self, message: str, level: str = "INFO") -> None:
        """Writes to both the external plaintext log file and the live TUI log screen safely from any thread context."""
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        
        # Clean terminal UI Rich formatting tags out for the plaintext file
        clean_msg = re.sub(r'\[/?.*?\]', '', message)
        
        try:
            with open(self.log_file_path, "a", encoding="utf-8") as f:
                f.write(f"[{timestamp}] [{level}] {clean_msg}\n")
        except Exception:
            pass # Shield runtime if local disk write permissions are completely broken
        
        # Safely route UI text updates depending on whether we are on the main or background thread
        if self.is_running:
            try:
                # 1. Assume we are calling from a background worker thread
                self.call_from_thread(self.query_one("#log-view", Log).write_line, message)
            except RuntimeError:
                # 2. Fallback: We are on the main thread, so call the UI layout update directly
                try:
                    self.query_one("#log-view", Log).write_line(message)
                except Exception:
                    pass

    def compose(self) -> ComposeResult:
        """Builds the layout structure of the application."""
        yield Header(show_clock=True)
        with Vertical(id="main-container"):
            yield Label("📁 Source Directories Target List:", classes="section-title")
            sources_preview = ", ".join(self.source_dirs) if self.source_dirs else "No target arguments passed!"
            yield Input(value=sources_preview, placeholder="Directories passed via terminal arguments...", disabled=True)
            
            yield Label("💾 Backup Target Destination (Local Path or Mounted NAS Server Share):", classes="section-title")
            default_dest = str(Path.home() / "Desktop")
            yield Input(id="dest-input", placeholder="e.g., /Volumes/YourNASShare/Backups", value=default_dest)
            
            yield Button("🚀 Start Compression & Backup", variant="success", id="start-btn")
            
            yield Label("📜 Live Process Logs:", classes="section-title")
            yield Log(id="log-view")
        yield Footer()

    def on_mount(self) -> None:
        """Initial validation check upon UI rendering."""
        self.write_to_log("🤖 Backup Engine Initialized.")
        self.write_to_log(f"📝 Persistent Log Path Active: {self.log_file_path}")
        
        if not self.source_dirs:
            self.write_to_log("❌ [red]Error: No source directories provided as arguments![/red]", "ERROR")
            self.write_to_log("💡 [yellow]Usage: python3 backup_tool.py /path/to/dir1 /path/to/dir2[/yellow]")
            self.query_one("#start-btn", Button).disabled = True
        else:
            self.write_to_log(f"🎯 Target paths captured: {len(self.source_dirs)} folders staged for archival.")

    @on(Button.Pressed, "#start-btn")
    def action_start_backup(self) -> None:
        """Event handler to catch button clicks or hotkey executions."""
        dest_dir = self.query_one("#dest-input", Input).value.strip()
        if not dest_dir:
            self.write_to_log("❌ [red]Error: Destination path field cannot be blank.[/red]", "WARNING")
            return
        
        self.query_one("#start-btn", Button).disabled = True
        self.execute_backup_pipeline(dest_dir)

    def safe_tar_add(self, tar: tarfile.TarFile, current_path: Path, arcname: str) -> None:
        """Recursively parses paths while elegantly skipping files that hit access permission walls."""
        try:
            if current_path.is_symlink():
                tar.add(current_path, arcname=arcname, recursive=False)
                return
                
            if current_path.is_file():
                tar.add(current_path, arcname=arcname)
            elif current_path.is_dir():
                tar.add(current_path, arcname=arcname, recursive=False)
                
                try:
                    for item in current_path.iterdir():
                        self.safe_tar_add(tar, item, os.path.join(arcname, item.name))
                except (PermissionError, OSError) as dir_err:
                    self.write_to_log(f"⚠️ [yellow]Skipped listing contents of directory due to lack of clearance: {current_path} ({dir_err})[/yellow]", "WARNING")
        except (PermissionError, OSError) as file_err:
            self.write_to_log(f"⚠️ [yellow]Skipped unreadable file/folder: {current_path} ({file_err})[/yellow]", "WARNING")

    @work(thread=True)
    def execute_backup_pipeline(self, dest_dir: str) -> None:
        """Background thread worker running high-efficiency processing and copy execution."""
        temp_archive_path = Path("/tmp") / self.archive_name
        dest_path = Path(dest_dir).expanduser().resolve()
        
        try:
            valid_sources = []
            for directory in self.source_dirs:
                p = Path(directory).expanduser().resolve()
                if p.exists() and p.is_dir():
                    valid_sources.append(p)
                else:
                    self.write_to_log(f"⚠️ [yellow]Skipping argument: '{directory}' is missing or invalid.[/yellow]", "WARNING")
            
            if not valid_sources:
                self.write_to_log("❌ [red]Fatal: Zero valid directories found to process.[/red]", "ERROR")
                return

            self.write_to_log("📦 [cyan]Spinning up high-efficiency XZ (LZMA2) compressor...[/cyan]")
            self.write_to_log(f"📝 Temporary Build File: {temp_archive_path}")
            
            with tarfile.open(temp_archive_path, "w:xz") as tar:
                for source in valid_sources:
                    self.write_to_log(f"🗜️ Packaging & Compressing: {source.name}...")
                    self.safe_tar_add(tar, source, source.name)
            
            self.write_to_log("✅ [green]Archive generation complete.[/green]")
            
            if not dest_path.exists():
                self.write_to_log(f"📁 Target folder missing. Creating layout: {dest_path}")
                dest_path.mkdir(parents=True, exist_ok=True)
            
            final_destination = dest_path / self.archive_name
            self.write_to_log(f"🚚 [cyan]Attempting high-fidelity metadata archive transfer to {final_destination}...[/cyan]")
            
            try:
                shutil.copy2(temp_archive_path, final_destination)
                self.write_to_log("🎉 [green]Success! Payload stored securely with full file metadata.[/green]")
            except (PermissionError, OSError) as os_err:
                self.write_to_log(f"⚠️ [yellow]NAS/Volume filesystem metadata lock encountered ({os_err}). Falling back to pure data stream copy strategy...[/yellow]", "WARNING")
                try:
                    shutil.copy(temp_archive_path, final_destination)
                    self.write_to_log("🎉 [green]Success! Payload transferred successfully via data stream fallback.[/green]")
                except Exception as stream_err:
                    self.write_to_log(f"❌ [red]Fatal transfer failure on data stream backup copy: {stream_err}[/red]", "ERROR")
                    raise stream_err
            
            if temp_archive_path.exists():
                os.remove(temp_archive_path)
                
        except Exception as global_err:
            self.write_to_log(f"❌ [red]Pipeline crashed: {str(global_err)}[/red]", "CRITICAL")
            with open(self.log_file_path, "a", encoding="utf-8") as f:
                f.write(f"--- TRACEBACK LOG ---\n{traceback.format_exc()}\n---------------------\n")
        finally:
            # We use call_from_thread here because execute_backup_pipeline runs on a worker thread
            self.call_from_thread(self.reset_ui_controls)

    def reset_ui_controls(self) -> None:
        """Re-enables the backup trigger button safely."""
        if self.source_dirs:
            self.query_one("#start-btn", Button).disabled = False

if __name__ == "__main__":
    arguments = sys.argv[1:]
    app = MacBackupApp(source_dirs=arguments)
    app.run()