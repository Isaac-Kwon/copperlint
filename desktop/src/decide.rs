//! What the app does, as pure functions of the mode, the host choice and the running daemon.

use crate::files::HostChoice;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    Start,
    Open { link_port: u16 },
    AfterSwitch,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Daemon {
    pub host: String,
    pub version: String,
    pub port: u16,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    FirstRun,
    StartSidecar,
    AskWindow,
    /// Setting "app", but the daemon has another host or version.
    MismatchApp,
    /// Setting "plugin" and no daemon.
    PluginNotRunning,
    /// Setting "plugin", a matching host, another version.
    PluginOtherVersion,
    /// Setting "plugin", but the app's daemon runs.
    PluginSettingAppDaemon,
    LoadLink {
        then_first_run: bool,
    },
    IgnoreLink,
    /// Wait for the old daemon to go, then decide again as for a start.
    WaitForExit,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mismatch {
    Host,
    Version,
}

/// The same truth table as the daemon's and the plugin's.
pub fn mismatch(
    setting: Option<HostChoice>,
    daemon: Option<(&str, &str)>,
    app_version: &str,
) -> Option<Mismatch> {
    let (host, version) = daemon?;
    match setting? {
        HostChoice::App if host != "app" => Some(Mismatch::Host),
        HostChoice::App if version != app_version => Some(Mismatch::Version),
        HostChoice::Plugin if host == "app" => Some(Mismatch::Host),
        _ => None,
    }
}

pub fn decide(
    mode: Mode,
    setting: Option<HostChoice>,
    daemon: Option<&Daemon>,
    app_version: &str,
) -> Action {
    match mode {
        Mode::Open { link_port } => match daemon {
            Some(d) if d.port == link_port => Action::LoadLink {
                then_first_run: setting.is_none(),
            },
            _ => Action::IgnoreLink,
        },
        Mode::AfterSwitch if daemon.is_some() => Action::WaitForExit,
        Mode::Start | Mode::AfterSwitch => match (setting, daemon) {
            (None, _) => Action::FirstRun,
            (Some(HostChoice::App), None) => Action::StartSidecar,
            (Some(HostChoice::App), Some(d)) => {
                if mismatch(setting, Some((&d.host, &d.version)), app_version).is_some() {
                    Action::MismatchApp
                } else {
                    Action::AskWindow
                }
            }
            (Some(HostChoice::Plugin), None) => Action::PluginNotRunning,
            (Some(HostChoice::Plugin), Some(d)) if d.host == "app" => {
                Action::PluginSettingAppDaemon
            }
            (Some(HostChoice::Plugin), Some(d)) if d.version != app_version => {
                Action::PluginOtherVersion
            }
            (Some(HostChoice::Plugin), Some(_)) => Action::AskWindow,
        },
    }
}

pub fn host_label(host: &str) -> &'static str {
    match host {
        "plugin" => "KiCad plugin",
        "app" => "desktop app",
        "cli" => "command line",
        _ => "older copperlint",
    }
}

/// The question for [`Action::MismatchApp`]: it names the version only where the versions differ.
pub fn mismatch_app_text(host: &str, version: &str, app_version: &str) -> String {
    let set_to = "copperlint is set to use the desktop app's background program";
    let from = host_label(host);
    if version == app_version {
        format!("{set_to}, but the one from the {from} is running.")
    } else if host == "app" {
        format!("{set_to} (version {app_version}), but the running one is version {version}.")
    } else {
        format!(
            "{set_to} (version {app_version}), but version {version} from the {from} is running."
        )
    }
}

pub fn window_title(
    setting: Option<HostChoice>,
    daemon: Option<(&str, &str)>,
    app_version: &str,
) -> String {
    match (mismatch(setting, daemon, app_version), daemon) {
        (Some(_), Some((host, version))) => {
            format!("copperlint - daemon {version} from {}", host_label(host))
        }
        _ => "copperlint".to_owned(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const V: &str = "0.2.0";
    const APP: Option<HostChoice> = Some(HostChoice::App);
    const PLUGIN: Option<HostChoice> = Some(HostChoice::Plugin);

    fn d(host: &str, version: &str) -> Daemon {
        Daemon {
            host: host.into(),
            version: version.into(),
            port: 8,
        }
    }

    fn start(setting: Option<HostChoice>, daemon: Option<Daemon>) -> Action {
        decide(Mode::Start, setting, daemon.as_ref(), V)
    }

    #[test]
    fn start_rows() {
        assert_eq!(start(None, None), Action::FirstRun);
        assert_eq!(start(None, Some(d("app", V))), Action::FirstRun);
        assert_eq!(start(APP, None), Action::StartSidecar);
        assert_eq!(start(APP, Some(d("app", V))), Action::AskWindow);
        for other in [
            d("app", "0.1.1"),
            d("plugin", V),
            d("cli", V),
            d("unknown", V),
        ] {
            assert_eq!(start(APP, Some(other)), Action::MismatchApp);
        }
        assert_eq!(start(PLUGIN, None), Action::PluginNotRunning);
        for host in ["plugin", "cli", "unknown"] {
            assert_eq!(start(PLUGIN, Some(d(host, V))), Action::AskWindow);
            assert_eq!(
                start(PLUGIN, Some(d(host, "0.1.1"))),
                Action::PluginOtherVersion
            );
        }
        for version in [V, "0.1.1"] {
            assert_eq!(
                start(PLUGIN, Some(d("app", version))),
                Action::PluginSettingAppDaemon
            );
        }
    }

    #[test]
    fn versions_compare_as_exact_strings() {
        assert_eq!(start(APP, Some(d("app", "0.2"))), Action::MismatchApp);
        assert_eq!(start(APP, Some(d("app", "0.2.0+x"))), Action::MismatchApp);
    }

    #[test]
    fn open_rows() {
        let open = Mode::Open { link_port: 8 };
        let daemon = d("plugin", "0.1.1");
        let load = |then_first_run| Action::LoadLink { then_first_run };
        for setting in [APP, PLUGIN] {
            assert_eq!(decide(open, setting, Some(&daemon), V), load(false));
        }
        assert_eq!(decide(open, None, Some(&daemon), V), load(true));
        assert_eq!(decide(open, APP, None, V), Action::IgnoreLink);
        let other = Mode::Open { link_port: 9 };
        assert_eq!(decide(other, APP, Some(&daemon), V), Action::IgnoreLink);
    }

    #[test]
    fn after_switch_rows() {
        let daemon = d("plugin", V);
        let mode = Mode::AfterSwitch;
        assert_eq!(decide(mode, APP, Some(&daemon), V), Action::WaitForExit);
        assert_eq!(decide(mode, APP, None, V), Action::StartSidecar);
    }

    #[test]
    fn mismatch_text_says_only_what_differs() {
        let same = mismatch_app_text("plugin", V, V);
        assert!(same.ends_with("but the one from the KiCad plugin is running."));
        assert!(!same.contains(V));
        let version = mismatch_app_text("app", "0.1.0", V);
        assert!(version.ends_with("(version 0.2.0), but the running one is version 0.1.0."));
        let both = mismatch_app_text("plugin", "0.1.0", V);
        assert!(both.ends_with("but version 0.1.0 from the KiCad plugin is running."));
    }

    #[test]
    fn mismatch_table() {
        assert_eq!(mismatch(APP, None, V), None);
        assert_eq!(mismatch(APP, Some(("app", V)), V), None);
        assert_eq!(mismatch(APP, Some(("cli", "1")), V), Some(Mismatch::Host));
        assert_eq!(
            mismatch(APP, Some(("app", "1")), V),
            Some(Mismatch::Version)
        );
        assert_eq!(mismatch(PLUGIN, Some(("app", V)), V), Some(Mismatch::Host));
        assert_eq!(mismatch(PLUGIN, Some(("plugin", "1")), V), None);
        assert_eq!(mismatch(None, Some(("app", "1")), V), None);
    }

    #[test]
    fn titles() {
        assert_eq!(window_title(APP, Some(("app", V)), V), "copperlint");
        assert_eq!(
            window_title(APP, Some(("unknown", "0.1.1")), V),
            "copperlint - daemon 0.1.1 from older copperlint"
        );
        assert_eq!(host_label("plugin"), "KiCad plugin");
        assert_eq!(host_label("app"), "desktop app");
        assert_eq!(host_label("cli"), "command line");
    }
}
