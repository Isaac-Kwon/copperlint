//! Checking for, offering and installing an update.

use crate::dialogs;
use crate::shell::{self, Shell};
use copperlint_desktop::client::{self, Shutdown};
use copperlint_desktop::files::DaemonInfo;
use copperlint_desktop::update::{AtStart, Connections, ExitHold, Freed, Release};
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
    /// The user asked earlier to install at the next start, and no daemon runs yet.
    Pending,
    /// The same, but a daemon was already up: ask before installing.
    PutOff,
}

static RUNNING: AtomicBool = AtomicBool::new(false);
static PENDING_TRIED: AtomicBool = AtomicBool::new(false);
static HOLD: ExitHold = ExitHold::new();

/// The last window was closed. `true`: an update is being installed, so the app keeps running
/// without a window and quits when the update flow ends. Called on the main thread: never blocks.
pub fn window_closed(app: &AppHandle) -> bool {
    if !HOLD.window_closed() {
        return false;
    }
    log::line("update: the window was closed; the update continues");
    let handle = app.clone();
    std::thread::spawn(move || {
        dialogs::info(
            &handle,
            "The update continues. copperlint closes by itself once the update is installed or \
             stopped.",
        );
    });
    true
}

/// Held for an install flow. When it ends without the installer taking over and its window was
/// closed meanwhile, the app quits: nobody is left in a windowless app.
struct Installing<'a>(&'a AppHandle);

impl Drop for Installing<'_> {
    fn drop(&mut self) {
        if HOLD.end() {
            log::line("update: ended after the window was closed; quitting");
            self.0.exit(0);
        }
    }
}

pub fn after_window(app: &AppHandle) {
    let settings = files::read_settings(&app.state::<Shell>().paths);
    let put_off = settings.pending_update.is_some();
    let tried = PENDING_TRIED.load(Ordering::SeqCst);
    match update::at_start(put_off, tried, settings.update_check) {
        AtStart::PutOff => check(app, Why::PutOff),
        AtStart::Check => check(app, Why::Start),
        AtStart::Nothing => {}
    }
}

/// Before the app starts its daemon: install an update that was put off.
pub fn pending(app: &AppHandle) {
    let settings = files::read_settings(&app.state::<Shell>().paths);
    if settings.pending_update.is_some() {
        PENDING_TRIED.store(true, Ordering::SeqCst);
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
                Why::Pending | Why::PutOff => set_pending(app, None),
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
            let put_off = if why == Why::PutOff {
                " You chose to install it at this start."
            } else {
                ""
            };
            let text = format!(
                "copperlint {} is available.{put_off}\n\n{notes}",
                found.version
            );
            if dialogs::confirm(app, &text, "Install now", "Later") {
                install(app, found, why);
            } else if why == Why::PutOff {
                set_pending(app, None);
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

/// Make the program free for the installer: stop the app's own daemon, then close the MCP
/// connections the person agreed to. `false`: do not install now; nothing was closed unless the
/// person agreed to it and the daemon had stopped. A connection that appears later is the
/// installer's to ask about.
fn release_program(app: &AppHandle, version: &str, why: Why) -> bool {
    let state = app.state::<Shell>();
    let sidecar = state.sidecar.as_deref();
    let running = client::healthy_daemon(&state.paths);
    let is_own = |info: &DaemonInfo| sidecar.is_some_and(|s| update::is_own_daemon(info, s));
    let (own, other) = match running {
        Some(info) if is_own(&info) => (Some(info), None),
        info => (None, info),
    };
    let status = own.as_ref().map(client::status).unwrap_or_default();
    let other_busy = other.is_some_and(|info| client::status(&info).busy);
    let connections = sidecar.map_or(Connections::None, client::mcp_connections);
    let decision = update::release(status, other_busy, &connections);
    log::line(&update::release_line(
        sidecar.is_some(),
        own.is_some(),
        status,
        other_busy,
        &connections,
        &decision,
    ));
    let approved = match decision {
        Release::Go => None,
        Release::Ask { text, pids } => {
            let text = format!(
                "copperlint has to close this before it can update:\n\n{text}\n\nThe AI tool \
                 stays open, but it loses its connection to copperlint: reconnect it (or restart \
                 it) after the update."
            );
            let yes = dialogs::confirm(app, &text, "Close and update", "Cancel");
            log::line(if yes {
                "update: closing the connections approved"
            } else {
                "update: closing the connections declined"
            });
            if !yes {
                return false;
            }
            Some(pids)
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
    };
    // Looked up each time: a connection may have started a new daemon since the last call.
    let stop = || {
        let Some(info) = client::healthy_daemon(&state.paths).filter(&is_own) else {
            return Shutdown::Accepted;
        };
        match client::stop_for_update(&info) {
            Shutdown::Accepted
                if !client::wait_gone(&state.paths, &info.instance_id, Duration::from_secs(15)) =>
            {
                Shutdown::Failed
            }
            answer => answer,
        }
    };
    let close = |pids: &[u32]| sidecar.is_some_and(|s| client::close_mcp_connections(s, pids));
    let freed = update::free_program(stop, approved.as_deref(), close);
    log::line(&format!("update: freed {freed:?}"));
    match freed {
        Freed::Yes => true,
        Freed::NotStopped(Shutdown::Busy(_)) => refuse(app, IN_USE, version, why),
        Freed::NotStopped(_) => {
            let text = "copperlint could not be stopped, so it was not updated.";
            dialogs::info(app, text);
            false
        }
        Freed::NotClosed => {
            let text = "The connections could not be closed, so copperlint was not updated.";
            dialogs::info(app, text);
            false
        }
    }
}

const IN_USE: &str = "copperlint is in use, so it cannot be updated now.";

/// Say why not, and offer to install at the next start. Always `false`.
fn refuse(app: &AppHandle, text: &str, version: &str, why: Why) -> bool {
    if why != Why::Pending && dialogs::confirm(app, text, "Update on next start", "Cancel") {
        log::line("update: put off to the next start");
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
    // The watch must not report the daemon stopped here. A put-off update is installed from inside
    // the start flow, which already holds the lock.
    let _flow = (why != Why::Pending).then(|| shell::flow_lock(app));
    HOLD.begin();
    let _installing = Installing(app);
    // The 10 s limit is for the check; the installer download may take longer.
    found.timeout = Some(Duration::from_secs(600));
    let host = found.download_url.host_str().unwrap_or("-");
    log::line(&format!("update: downloading from {host}"));
    let bytes = match tauri::async_runtime::block_on(found.download(|_, _| {}, || {})) {
        Ok(bytes) => bytes,
        Err(error) => return install_failed(app, &format!("{error:?}")),
    };
    log::line("update: downloaded");
    if !release_program(app, &found.version, why) {
        return;
    }
    set_pending(app, None);
    match found.install(bytes) {
        // On Windows the installer ends this process and starts the new version itself.
        Ok(()) => app.restart(),
        Err(error) => install_failed(app, &format!("{error:?}")),
    }
}
