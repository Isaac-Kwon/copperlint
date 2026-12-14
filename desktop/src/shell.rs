//! Windows, menu and the start, open, switch and stopped flows.

use crate::{dialogs, updating};
use copperlint_desktop::argv::{Invocation, LaunchLink};
use copperlint_desktop::client::{self, CanRefuse, Opened, Shutdown};
use copperlint_desktop::decide::{self, Action, Daemon, Mode};
use copperlint_desktop::files::{self, DaemonInfo, HostChoice, Paths, Registration};
use copperlint_desktop::guard::{self, ExternalLimit, Verdict};
use copperlint_desktop::i18n::{self, Lang};
use copperlint_desktop::{log, APP_VERSION};
use serde_json::json;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU16, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::webview::{DownloadEvent, NewWindowResponse};
use tauri::{AppHandle, Manager, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder, Wry};

fn splash(lang: Lang) -> &'static str {
    match lang {
        Lang::En => "index.html",
        Lang::Ko => "index.ko.html",
    }
}

fn stopped_url(lang: Lang) -> &'static str {
    match lang {
        Lang::En => "http://tauri.localhost/stopped.html",
        Lang::Ko => "http://tauri.localhost/stopped.ko.html",
    }
}

/// The language now: read again for every text, so a change in the window's Settings applies to
/// the next dialog.
pub fn lang(app: &AppHandle) -> Lang {
    i18n::current(&shell(app).paths)
}

pub struct Shell {
    pub paths: Paths,
    pub sidecar: Option<PathBuf>,
    /// Port of the daemon the windows belong to; 0 while there is none.
    port: AtomicU16,
    windows: AtomicU32,
    /// Counts loaded launch links, so that a request for a window can be seen to arrive.
    links: AtomicU64,
    /// Held while a start or stop flow is talking to the user.
    flow: Mutex<()>,
    first_run_open: AtomicBool,
}

fn shell(app: &AppHandle) -> tauri::State<'_, Shell> {
    app.state::<Shell>()
}

#[cfg(debug_assertions)]
fn bundled_sidecar(_app: &AppHandle) -> Option<PathBuf> {
    std::env::var_os("COPPERLINT_SIDECAR").map(PathBuf::from)
}

#[cfg(not(debug_assertions))]
fn bundled_sidecar(app: &AppHandle) -> Option<PathBuf> {
    let dir = app.path().resource_dir().ok()?;
    let path = dir.join("copperlint").join("copperlint.exe");
    // The daemon compares this with its own program path, which has no verbatim prefix.
    let text = path.to_string_lossy();
    let plain = text.strip_prefix(r"\\?\").unwrap_or(&text);
    Some(PathBuf::from(plain.to_owned()))
}

fn register(paths: &Paths, sidecar: Option<&PathBuf>) {
    // A development build registers itself only in an explicitly chosen data folder.
    if cfg!(debug_assertions) && std::env::var_os("COPPERLINT_DATA_DIR").is_none() {
        return;
    }
    let (Ok(exe), Some(sidecar)) = (std::env::current_exe(), sidecar) else {
        log::line("register: no bundled program, desktop.json not written");
        return;
    };
    if let Err(error) = Registration::new(&exe, sidecar, APP_VERSION).write(paths) {
        log::line(&format!("register: failed ({})", error.kind()));
    }
}

/// Called once from the Tauri setup hook.
pub fn setup(app: &AppHandle, paths: Paths, invocation: Invocation) -> tauri::Result<()> {
    let sidecar = bundled_sidecar(app);
    register(&paths, sidecar.as_ref());
    let settings = files::read_settings(&paths);
    app.manage(Shell {
        paths,
        sidecar,
        port: AtomicU16::new(0),
        windows: AtomicU32::new(0),
        links: AtomicU64::new(0),
        flow: Mutex::new(()),
        first_run_open: AtomicBool::new(false),
    });
    let lang = i18n::current(&shell(app).paths);
    build_menu(app, settings.update_check, lang)?;
    new_window(app, "main", WebviewUrl::App(splash(lang).into()))?;

    let handle = app.clone();
    std::thread::spawn(move || watch(&handle));
    let handle = app.clone();
    std::thread::spawn(move || first_launch(&handle, invocation));
    Ok(())
}

fn first_launch(app: &AppHandle, invocation: Invocation) {
    match invocation {
        Invocation::Open(link) => {
            if !open_link(app, &link) {
                // Nothing to show for the refused link; continue as a plain start.
                run_flow(app, Mode::Start);
            }
        }
        Invocation::AfterSwitch => run_flow(app, Mode::AfterSwitch),
        Invocation::Start => run_flow(app, Mode::Start),
        Invocation::Ignored => {
            log::line("argv: ignored unknown arguments");
            run_flow(app, Mode::Start);
        }
    }
    updating::after_window(app);
}

/// Arguments forwarded by a second instance. Runs on the main thread, so it must not block.
pub fn second_instance(app: &AppHandle, invocation: Invocation) {
    let handle = app.clone();
    match invocation {
        Invocation::Start => focus(app),
        Invocation::Open(link) => {
            std::thread::spawn(move || open_link(&handle, &link));
        }
        Invocation::AfterSwitch => {
            std::thread::spawn(move || run_flow(&handle, Mode::AfterSwitch));
        }
        Invocation::Ignored => log::line("argv: ignored unknown arguments"),
    }
}

fn focus(app: &AppHandle) {
    let windows = app.webview_windows();
    if let Some(window) = windows.get("main").or_else(|| windows.values().next()) {
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

fn open_external(limit: &Mutex<ExternalLimit>, url: &Url) {
    let allowed = limit
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .take(Instant::now());
    let origin = guard::log_origin(url);
    if !allowed {
        log::line(&format!(
            "guard: denied, too many external links ({origin})"
        ));
        return;
    }
    log::line(&format!("guard: opened in the system browser ({origin})"));
    let url = url.to_string();
    std::thread::spawn(move || {
        if tauri_plugin_opener::open_url(url, None::<&str>).is_err() {
            log::line("guard: the system browser could not be opened");
        }
    });
}

/// Every app window is built here, so every one has the same guard.
fn new_window(app: &AppHandle, label: &str, url: WebviewUrl) -> tauri::Result<WebviewWindow> {
    let limit = Arc::new(Mutex::new(ExternalLimit::default()));
    let nav_limit = Arc::clone(&limit);
    let (on_nav, on_new, on_download) = (app.clone(), app.clone(), app.clone());
    let port = |app: &AppHandle| shell(app).port.load(Ordering::SeqCst);
    let builder = WebviewWindowBuilder::new(app, label, url)
        .title("copperlint")
        .inner_size(1280.0, 860.0)
        // Leave drag and drop to the page, as in a browser.
        .disable_drag_drop_handler()
        .on_navigation(move |url| match guard::classify(url, port(&on_nav)) {
            Verdict::Allow => true,
            Verdict::External => {
                open_external(&nav_limit, url);
                false
            }
            Verdict::Deny => {
                log::line(&format!("guard: denied a {}: address", url.scheme()));
                false
            }
        })
        .on_new_window(move |url, _features| {
            let port = port(&on_new);
            if guard::is_daemon_origin(&url, port) {
                // Built on another thread: creating a webview inside this handler deadlocks.
                let app = on_new.clone();
                std::thread::spawn(move || {
                    let n = shell(&app).windows.fetch_add(1, Ordering::SeqCst) + 1;
                    if new_window(&app, &format!("w{n}"), WebviewUrl::External(url)).is_err() {
                        log::line("window: could not create a second window");
                    }
                });
            } else if guard::classify(&url, port) == Verdict::External {
                open_external(&limit, &url);
            } else {
                log::line(&format!("guard: denied a new {}: window", url.scheme()));
            }
            NewWindowResponse::Deny
        })
        .on_download(move |_webview, event| match event {
            DownloadEvent::Requested { url, .. } => {
                let ok = guard::is_daemon_origin(&url, port(&on_download));
                if !ok {
                    log::line("guard: denied a download");
                }
                ok
            }
            _ => true,
        });
    // Development only: a script run in every page, to check what web content can reach.
    #[cfg(debug_assertions)]
    let builder = match std::env::var_os("COPPERLINT_DESKTOP_PROBE")
        .and_then(|p| std::fs::read_to_string(p).ok())
    {
        Some(script) => builder.initialization_script(script),
        None => builder,
    };
    builder.build()
}

fn set_title(app: &AppHandle, title: &str) {
    for window in app.webview_windows().values() {
        let _ = window.set_title(title);
    }
}

/// Load a launch link in the main window. `false`: the link was not for the current daemon.
fn open_link(app: &AppHandle, link: &LaunchLink) -> bool {
    let state = shell(app);
    let daemon = files::read_daemon(&state.paths).map(|info| as_daemon(&state, &info));
    let setting = files::read_host(&state.paths);
    let mode = Mode::Open {
        link_port: link.port,
    };
    let Action::LoadLink { then_first_run } =
        decide::decide(mode, setting, daemon.as_ref(), APP_VERSION)
    else {
        log::line("open: ignored a link for another daemon");
        return false;
    };
    let Ok(url) = Url::parse(&link.url) else {
        return false;
    };
    state.port.store(link.port, Ordering::SeqCst);
    let loaded = match app.get_webview_window("main") {
        Some(window) => window.navigate(url),
        None => new_window(app, "main", WebviewUrl::External(url)).map(|_| ()),
    };
    if loaded.is_err() {
        log::line("open: the window could not load the link");
        return true;
    }
    state.links.fetch_add(1, Ordering::SeqCst);
    log::line("open: loaded a launch link");
    let pair = daemon
        .as_ref()
        .map(|d| (d.host.as_str(), d.version.as_str()));
    set_title(
        app,
        &decide::window_title(lang(app), setting, pair, APP_VERSION),
    );
    focus(app);
    if then_first_run && !state.first_run_open.swap(true, Ordering::SeqCst) {
        first_run(app, i18n::btn_later(lang(app)));
        state.first_run_open.store(false, Ordering::SeqCst);
    }
    true
}

fn as_daemon(state: &Shell, info: &DaemonInfo) -> Daemon {
    let modified = |p: &std::path::Path| std::fs::metadata(p).and_then(|m| m.modified()).ok();
    let own = state.sidecar.as_deref();
    let stale = decide::stale(
        &info.host,
        &info.exe,
        own,
        own.and_then(modified),
        modified(&state.paths.daemon()),
    );
    Daemon {
        host: info.host.clone(),
        version: info.version.clone(),
        port: info.port,
        stale,
    }
}

fn choose_host(app: &AppHandle, host: HostChoice) -> bool {
    let written = files::write_host(&shell(app).paths, host).is_ok();
    if written {
        log::line(&format!("host: setting changed to {host:?} by the app"));
    } else {
        dialogs::info(app, i18n::choice_not_saved(lang(app)));
    }
    written
}

/// Ask which program runs the daemon. `false`: nothing was chosen.
fn first_run(app: &AppHandle, third: &str) -> bool {
    let l = lang(app);
    let text = i18n::first_run(l, APP_VERSION);
    let labels = [i18n::btn_desktop_app(l), i18n::btn_kicad_plugin(l), third];
    match dialogs::choose(app, &text, labels) {
        Some(0) => choose_host(app, HostChoice::App),
        Some(_) => choose_host(app, HostChoice::Plugin),
        None => false,
    }
}

/// Stop a daemon, never a working one. `true` once it is gone.
fn stop_daemon(app: &AppHandle, info: &DaemonInfo) -> bool {
    let l = lang(app);
    let body = match client::can_refuse(info) {
        CanRefuse::Yes => json!({ "if_idle": true }),
        CanRefuse::No => {
            let text = i18n::stop_old_confirm(l);
            if !dialogs::confirm(app, text, i18n::btn_stop_it(l), i18n::btn_cancel(l)) {
                return false;
            }
            json!({})
        }
        CanRefuse::Unknown => {
            dialogs::info(app, i18n::no_answer_not_stopped(l));
            return false;
        }
    };
    match client::shutdown(info, &body) {
        Shutdown::Accepted => {
            let limit = Duration::from_secs(15);
            let gone = client::wait_gone(&shell(app).paths, &info.instance_id, limit);
            if !gone {
                dialogs::info(app, i18n::not_stopped_yet(l));
            }
            gone
        }
        Shutdown::Busy(n) => {
            dialogs::info(app, &i18n::busy(l, n));
            false
        }
        Shutdown::Failed => {
            dialogs::info(app, i18n::could_not_stop(l));
            false
        }
    }
}

fn open_in_browser(app: &AppHandle, info: &DaemonInfo) {
    let l = lang(app);
    match client::ask_window(info, "browser") {
        Some(Opened::Console) => dialogs::info(app, i18n::link_on_console(l)),
        Some(_) => {}
        None => dialogs::info(app, i18n::browser_failed(l)),
    }
}

/// Ask the daemon for a window in this app; it answers by starting the app with the link.
/// Quits when no window can be had.
fn ask_app_window(app: &AppHandle, info: &DaemonInfo) {
    let state = shell(app);
    let before = state.links.load(Ordering::SeqCst);
    let message: &str = match client::ask_window(info, "app") {
        Some(Opened::App) => {
            let end = Instant::now() + Duration::from_secs(20);
            while Instant::now() < end {
                if state.links.load(Ordering::SeqCst) != before {
                    return;
                }
                std::thread::sleep(Duration::from_millis(100));
            }
            i18n::window_not_sent(lang(app))
        }
        Some(Opened::Browser) => i18n::opened_in_browser_instead(lang(app)),
        Some(Opened::Console) => i18n::link_on_console(lang(app)),
        None => i18n::no_window_try_again(lang(app)),
    };
    dialogs::info(app, message);
    app.exit(0);
}

/// Taken by every flow that talks to the user or changes the daemon, the update included, so that
/// the watch does not report a daemon stopped on purpose. Not reentrant.
pub fn flow_lock(app: &AppHandle) -> MutexGuard<'_, ()> {
    shell(app)
        .inner()
        .flow
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
}

fn run_flow(app: &AppHandle, mode: Mode) {
    let _flow = flow_lock(app);
    flow(app, mode);
}

/// Decide, act, and decide again until a window is asked for or the app quits.
/// The caller holds the flow lock.
fn flow(app: &AppHandle, mut mode: Mode) {
    let state = shell(app);
    loop {
        let setting = files::read_host(&state.paths);
        let info = client::healthy_daemon(&state.paths);
        let daemon = info.as_ref().map(|i| as_daemon(&state, i));
        let action = decide::decide(mode, setting, daemon.as_ref(), APP_VERSION);
        log::line(&format!("flow: {action:?}"));
        match (action, info) {
            (Action::WaitForExit, Some(info)) => {
                let limit = Duration::from_secs(20);
                client::wait_gone(&state.paths, &info.instance_id, limit);
                mode = Mode::Start;
            }
            (Action::FirstRun, _) => {
                if !first_run(app, i18n::btn_quit(lang(app))) {
                    return app.exit(0);
                }
                mode = Mode::Start;
            }
            (Action::StartSidecar, _) => {
                updating::pending(app);
                let started = match &state.sidecar {
                    Some(sidecar) => client::start_sidecar(&state.paths, sidecar, lang(app)),
                    None => Err(i18n::no_bundled_program(lang(app)).to_owned()),
                };
                match started {
                    // Another program may have started one in the meantime: decide again.
                    Ok(info) if info.host != "app" || info.version != APP_VERSION => {
                        mode = Mode::Start;
                    }
                    Ok(info) => return ask_app_window(app, &info),
                    Err(message) => {
                        log::line("flow: the bundled program did not start");
                        dialogs::info(app, &message);
                        return app.exit(0);
                    }
                }
            }
            (Action::AskWindow, Some(info)) => return ask_app_window(app, &info),
            (Action::MismatchApp, Some(info)) => {
                let l = lang(app);
                let text = if decide::mismatch(
                    setting,
                    Some((&info.host, &info.version)),
                    APP_VERSION,
                )
                .is_some()
                {
                    decide::mismatch_app_text(l, &info.host, &info.version, APP_VERSION)
                } else {
                    log::line("flow: the running daemon is another copy's or older than this app's program");
                    i18n::stale_app_daemon(l).to_owned()
                };
                let labels = [
                    i18n::btn_switch_stop_start(l),
                    i18n::btn_open_browser(l),
                    i18n::btn_quit(l),
                ];
                match dialogs::choose(app, &text, labels) {
                    // Refused or done, the next round looks again.
                    Some(0) => {
                        stop_daemon(app, &info);
                    }
                    Some(_) => {
                        open_in_browser(app, &info);
                        return app.exit(0);
                    }
                    None => return app.exit(0),
                }
            }
            (Action::PluginNotRunning, _) => {
                let l = lang(app);
                let text = i18n::plugin_not_running(l);
                let (yes, no) = (i18n::btn_switch_to_app(l), i18n::btn_quit(l));
                let switch = dialogs::confirm(app, text, yes, no);
                if !switch || !choose_host(app, HostChoice::App) {
                    return app.exit(0);
                }
            }
            (Action::PluginOtherVersion, Some(info)) => {
                let l = lang(app);
                let text = i18n::plugin_other_version(l, &info.version, &info.host, APP_VERSION);
                let labels = [
                    i18n::btn_open_here_anyway(l),
                    i18n::btn_open_browser(l),
                    i18n::btn_quit(l),
                ];
                match dialogs::choose(app, &text, labels) {
                    Some(0) => return ask_app_window(app, &info),
                    Some(_) => {
                        open_in_browser(app, &info);
                        return app.exit(0);
                    }
                    None => return app.exit(0),
                }
            }
            (Action::PluginSettingAppDaemon, Some(info)) => {
                let l = lang(app);
                let text = i18n::plugin_setting_app_daemon(l);
                let labels = [
                    i18n::btn_open_anyway(l),
                    i18n::btn_stop_it(l),
                    i18n::btn_quit(l),
                ];
                match dialogs::choose(app, text, labels) {
                    Some(0) => return ask_app_window(app, &info),
                    Some(_) => {
                        stop_daemon(app, &info);
                    }
                    None => return app.exit(0),
                }
            }
            // The link actions belong to `open_link`; the others always come with a daemon.
            _ => return,
        }
    }
}

/// While a window shows the dashboard, check every 3 s that its daemon is still there. Silent while
/// a flow or an update holds the flow lock.
fn watch(app: &AppHandle) {
    let mut misses = 0;
    loop {
        std::thread::sleep(Duration::from_secs(3));
        let state = shell(app);
        let port = state.port.load(Ordering::SeqCst);
        let Ok(_flow) = state.flow.try_lock() else {
            misses = 0;
            continue;
        };
        let alive =
            port == 0 || client::healthy_daemon(&state.paths).is_some_and(|d| d.port == port);
        misses = if alive { 0 } else { misses + 1 };
        // Two misses in a row, so one slow answer is not reported as a stop.
        if misses < 2 {
            continue;
        }
        misses = 0;
        log::line("watch: the daemon is gone");
        state.port.store(0, Ordering::SeqCst);
        let l = lang(app);
        if let Ok(url) = Url::parse(stopped_url(l)) {
            for window in app.webview_windows().values() {
                let _ = window.navigate(url.clone());
            }
        }
        set_title(app, "copperlint");
        let text = i18n::daemon_stopped(l);
        if dialogs::confirm(app, text, i18n::btn_start_again(l), i18n::btn_quit(l)) {
            flow(app, Mode::Start);
        } else {
            app.exit(0);
        }
    }
}

fn build_menu(app: &AppHandle, update_check: bool, lang: Lang) -> tauri::Result<()> {
    let item = |id: &str, text: &str| MenuItem::with_id(app, id, text, true, None::<&str>);
    let check = item("check", i18n::menu_check(lang))?;
    let browser = item("browser", i18n::menu_browser(lang))?;
    let about = item("about", i18n::menu_about(lang))?;
    let on_start = CheckMenuItem::with_id(
        app,
        "check-on-start",
        i18n::menu_check_on_start(lang),
        true,
        update_check,
        None::<&str>,
    )?;
    let first_line = PredefinedMenuItem::separator(app)?;
    let second_line = PredefinedMenuItem::separator(app)?;
    let submenu = Submenu::with_items(
        app,
        "copperlint",
        true,
        &[
            &browser,
            &first_line,
            &check,
            &on_start,
            &second_line,
            &about,
        ],
    )?;
    app.set_menu(Menu::with_items(app, &[&submenu])?)?;
    app.on_menu_event(move |app, event| menu_event(app, event.id().as_ref(), &on_start));
    Ok(())
}

fn menu_event(app: &AppHandle, id: &str, on_start: &CheckMenuItem<Wry>) {
    let handle = app.clone();
    match id {
        "check" => {
            std::thread::spawn(move || updating::check(&handle, updating::Why::Menu));
        }
        "check-on-start" => {
            let paths = &shell(app).paths;
            let mut settings = files::read_settings(paths);
            settings.update_check = on_start.is_checked().unwrap_or(!settings.update_check);
            if files::write_settings(paths, &settings).is_err() {
                log::line("settings: could not be saved");
            }
        }
        "browser" => {
            std::thread::spawn(
                move || match client::healthy_daemon(&shell(&handle).paths) {
                    Some(info) => open_in_browser(&handle, &info),
                    None => dialogs::info(&handle, i18n::not_running(lang(&handle))),
                },
            );
        }
        "about" => {
            std::thread::spawn(move || about(&handle));
        }
        _ => {}
    }
}

fn about(app: &AppHandle) {
    let l = lang(app);
    let daemon = client::healthy_daemon(&shell(app).paths).map_or_else(
        || i18n::not_running_short(l).to_owned(),
        |d| i18n::about_daemon(l, &d.version, &d.host),
    );
    dialogs::info(app, &i18n::about(l, APP_VERSION, &daemon));
}
