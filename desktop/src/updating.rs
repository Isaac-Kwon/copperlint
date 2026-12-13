//! Checking for, offering and installing an update.

use crate::dialogs;
use crate::shell::Shell;
use copperlint_desktop::client::{self, Shutdown};
use copperlint_desktop::update::{Connections, Release};
use copperlint_desktop::{files, log, update};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;
use tauri::{AppHandle, Manager, Url};
use tauri_plugin_updater::{Update, UpdaterExt};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Why {
    /// The check after start: silent unless there is an update.
    Start,
    Menu,
    /// The user asked earlier to install at the next start.
    Pending,
}

static RUNNING: AtomicBool = AtomicBool::new(false);

pub fn after_window(app: &AppHandle) {
    if files::read_settings(&app.state::<Shell>().paths).update_check {
        check(app, Why::Start);
    }
}

/// Before the app starts its daemon: install an update that was put off.
pub fn pending(app: &AppHandle) {
    let settings = files::read_settings(&app.state::<Shell>().paths);
    if settings.pending_update.is_some() {
        check(app, Why::Pending);
    }
}

fn set_pending(app: &AppHandle, version: Option<String>) {
    let paths = &app.state::<Shell>().paths;
    let mut settings = files::read_settings(paths);
    settings.pending_update = version;
    if files::write_settings(paths, &settings).is_err() {
        log::line("settings: could not be saved");
    }
}

fn configured_pubkey(app: &AppHandle) -> String {
    let updater = app.config().plugins.0.get("updater");
    let pubkey = updater.and_then(|u| u["pubkey"].as_str());
    pubkey.unwrap_or_default().to_owned()
}

/// Release builds use the configured address only.
fn endpoint(app: &AppHandle) -> Option<Url> {
    #[cfg(debug_assertions)]
    if let Ok(text) = std::env::var("COPPERLINT_UPDATE_ENDPOINT") {
        return Url::parse(&text).ok();
    }
    let text = app.config().plugins.0.get("updater")?["endpoints"][0].as_str()?;
    Url::parse(text).ok()
}

fn fetch(app: &AppHandle, endpoint: Url) -> tauri_plugin_updater::Result<Option<Update>> {
    let handle = app.clone();
    let updater = app
        .updater_builder()
        .endpoints(vec![endpoint])?
        .timeout(Duration::from_secs(10))
        // Replaces the plugin's own hook, so its cleanup is repeated here.
        .on_before_exit(move || {
            log::line("update: running the installer");
            handle.cleanup_before_exit();
        })
        .build()?;
    tauri::async_runtime::block_on(updater.check())
}

pub fn check(app: &AppHandle, why: Why) {
    if RUNNING.swap(true, Ordering::SeqCst) {
        return;
    }
    check_once(app, why);
    RUNNING.store(false, Ordering::SeqCst);
}

fn check_once(app: &AppHandle, why: Why) {
    let endpoint = endpoint(app).filter(|_| update::is_configured(&configured_pubkey(app)));
    let Some(endpoint) = endpoint else {
        log::line("update: not configured");
        if why == Why::Menu {
            dialogs::info(app, "Updates are not configured in this build.");
        }
        return;
    };
    let host = endpoint.host_str().unwrap_or("-").to_owned();
    match fetch(app, endpoint) {
        Ok(None) => {
            log::line(&format!("update: {host} none"));
            match why {
                Why::Menu => dialogs::info(app, "copperlint is up to date."),
                Why::Pending => set_pending(app, None),
                Why::Start => {}
            }
        }
        Ok(Some(found)) => {
            log::line(&format!("update: {host} v{}", found.version));
            if why == Why::Pending {
                install(app, found, why);
                return;
            }
            let notes = update::short_notes(found.body.as_deref().unwrap_or_default());
            let text = format!("copperlint {} is available.\n\n{notes}", found.version);
            if dialogs::confirm(app, &text, "Install now", "Later") {
                install(app, found, why);
            }
        }
        Err(error) => {
            let kind = update::error_kind(&format!("{error:?}"));
            log::line(&format!("update: {host} error {kind}"));
            if why == Why::Menu {
                dialogs::info(app, "Could not check for updates.");
            }
        }
    }
}

/// Tells the passive installer that the person agreed to close the MCP connections.
const CLOSE_MCP_VAR: &str = "COPPERLINT_CLOSE_MCP";

/// Make the program free for the installer: stop the app's own daemon, and close this install's MCP
/// connections if the person agrees. `false`: do not install now; then nothing was stopped or closed
/// unless the person agreed to it.
fn release_program(app: &AppHandle, version: &str, why: Why) -> bool {
    let state = app.state::<Shell>();
    let sidecar = state.sidecar.as_deref();
    let own = client::healthy_daemon(&state.paths)
        .filter(|info| sidecar.is_some_and(|s| update::is_own_daemon(info, s)));
    let status = own.as_ref().map(client::status).unwrap_or_default();
    let connections = sidecar.map_or(Connections::None, client::mcp_connections);
    match update::release(status, &connections) {
        Release::Go => {}
        Release::Ask(found) => {
            let text = format!(
                "copperlint has to close this before it can update:\n\n{found}\n\nThe AI tool \
                 stays open, but it loses its connection to copperlint: reconnect it (or restart \
                 it) after the update."
            );
            if !dialogs::confirm(app, &text, "Close and update", "Cancel") {
                return false;
            }
            if !sidecar.is_some_and(client::close_mcp_connections) {
                let text = "The connections could not be closed, so copperlint was not updated.";
                dialogs::info(app, text);
                return false;
            }
            std::env::set_var(CLOSE_MCP_VAR, "1");
        }
        Release::InUse => return refuse(app, IN_USE, version, why),
        Release::Chat => {
            let text = "A chat is open in copperlint's window, so copperlint cannot be updated \
                        now. End the chat first (AI chat tab, End).";
            return refuse(app, text, version, why);
        }
        Release::AiTool => {
            let text = "An AI tool is connected to copperlint (MCP), so it cannot be updated now. \
                        Close that tool first.";
            return refuse(app, text, version, why);
        }
    }
    let Some(info) = own else {
        return true;
    };
    match client::stop_for_update(&info) {
        Shutdown::Accepted => {
            client::wait_gone(&state.paths, &info.instance_id, Duration::from_secs(15))
        }
        Shutdown::Busy(_) => refuse(app, IN_USE, version, why),
        Shutdown::Failed => {
            let text = "copperlint could not be stopped, so it was not updated.";
            dialogs::info(app, text);
            false
        }
    }
}

const IN_USE: &str = "copperlint is in use, so it cannot be updated now.";

/// Say why not, and offer to install at the next start. Always `false`.
fn refuse(app: &AppHandle, text: &str, version: &str, why: Why) -> bool {
    if why != Why::Pending && dialogs::confirm(app, text, "Update on next start", "Cancel") {
        set_pending(app, Some(version.to_owned()));
    }
    false
}

fn install_failed(app: &AppHandle, debug: &str) {
    let kind = update::error_kind(debug);
    log::line(&format!("update: install failed, error {kind}"));
    dialogs::info(app, "The update could not be installed.");
}

/// The installer is downloaded and its signature checked while the daemon still runs, so that a
/// failed download or a bad signature leaves copperlint as it was.
fn install(app: &AppHandle, mut found: Update, why: Why) {
    // The 10 s limit is for the check; the installer download may take longer.
    found.timeout = Some(Duration::from_secs(600));
    let host = found.download_url.host_str().unwrap_or("-");
    log::line(&format!("update: downloading from {host}"));
    let bytes = match tauri::async_runtime::block_on(found.download(|_, _| {}, || {})) {
        Ok(bytes) => bytes,
        Err(error) => return install_failed(app, &format!("{error:?}")),
    };
    if !release_program(app, &found.version, why) {
        return;
    }
    set_pending(app, None);
    match found.install(bytes) {
        // On Windows the installer ends this process and starts the new version itself.
        Ok(()) => app.restart(),
        Err(error) => {
            std::env::remove_var(CLOSE_MCP_VAR);
            install_failed(app, &format!("{error:?}"));
        }
    }
}
