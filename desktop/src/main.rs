//! copperlint desktop: a window onto the local copperlint daemon.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod dialogs;
mod shell;
mod updating;

use copperlint_desktop::argv::{self, Invocation};
use copperlint_desktop::files::Paths;
use copperlint_desktop::{log, APP_VERSION};

fn invocation(args: &[std::ffi::OsString]) -> Invocation {
    let text: Option<Vec<&str>> = args.iter().map(|a| a.to_str()).collect();
    text.map_or(Invocation::Ignored, |t| argv::parse(&t))
}

fn main() {
    let paths = Paths::from_env();
    log::init(paths.log());
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let first = invocation(&args);

    #[allow(unused_mut)]
    let mut context = tauri::generate_context!();
    // Development only: let a local test server deliver updates over plain http.
    #[cfg(debug_assertions)]
    if std::env::var_os("COPPERLINT_UPDATE_ENDPOINT").is_some() {
        if let Some(updater) = context.config_mut().plugins.0.get_mut("updater") {
            updater["dangerousInsecureTransportProtocol"] = true.into();
        }
    }

    let app = tauri::Builder::default()
        // First, so that a second instance forwards its arguments and exits before anything else.
        .plugin(tauri_plugin_single_instance::init(|app, argv, _cwd| {
            let args: Vec<std::ffi::OsString> = argv.iter().skip(1).map(Into::into).collect();
            shell::second_instance(app, invocation(&args));
        }))
        .plugin(tauri_plugin_updater::Builder::new().build())
        .setup(move |app| {
            log::line(&format!("start: copperlint desktop {APP_VERSION}"));
            shell::setup(app.handle(), paths.clone(), first.clone())?;
            Ok(())
        })
        .build(context);
    let Ok(app) = app else {
        log::line("start: the window system could not start");
        std::process::exit(1);
    };
    app.run(|app, event| {
        if let tauri::RunEvent::ExitRequested { code, api, .. } = event {
            // Closing the last window must not end an install half way.
            if code.is_none() && updating::window_closed(app) {
                api.prevent_exit();
                return;
            }
            log::line(&log::exit_line(code));
        }
    });
}
