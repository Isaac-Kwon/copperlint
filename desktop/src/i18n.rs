//! The language of everything the shell itself shows, and its texts.
//!
//! One setting for the whole product: `window.language` in `settings.json` of the data folder
//! (`auto`, `en` or `ko`). `auto` follows the Windows user interface language. Every message is one
//! function with one match arm per language, so the compiler checks that both exist. Messages with
//! values take them as arguments: no fragments of translated text are joined.

use crate::files::Paths;
use serde_json::Value;

pub const SETTINGS_SCHEMA: &str = "copperlint/settings@0";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Lang {
    En,
    Ko,
}

/// The person's choice in the window's Settings.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Choice {
    Auto,
    Lang(Lang),
}

/// The choice in the content of `settings.json`. A missing or unreadable file, a wrong schema, a
/// missing key or a value that is not `auto`, `en` or `ko` all mean `auto`.
pub fn parse_choice(content: Option<&[u8]>) -> Choice {
    let value: Option<Value> = content.and_then(|c| serde_json::from_slice(c).ok());
    let value = value.filter(|v| v.get("schema").and_then(Value::as_str) == Some(SETTINGS_SCHEMA));
    let choice = value
        .as_ref()
        .and_then(|v| v.get("values")?.get("window.language")?.as_str());
    match choice {
        Some("en") => Choice::Lang(Lang::En),
        Some("ko") => Choice::Lang(Lang::Ko),
        _ => Choice::Auto,
    }
}

/// Windows language id (`GetUserDefaultUILanguage`): Korean when the primary language is 0x12.
pub fn lang_from_id(id: u16) -> Lang {
    if id & 0x3ff == 0x12 {
        Lang::Ko
    } else {
        Lang::En
    }
}

/// Other platforms: the first of `LC_ALL` and `LANG` that is set, such as `ko_KR.UTF-8`.
pub fn lang_from_env(lc_all: Option<&str>, lang: Option<&str>) -> Lang {
    let first = [lc_all, lang].into_iter().flatten().find(|v| !v.is_empty());
    match first {
        Some(v) if v.starts_with("ko") => Lang::Ko,
        _ => Lang::En,
    }
}

/// The language the choice results in.
pub fn resolve(choice: Choice, os: Lang) -> Lang {
    match choice {
        Choice::Auto => os,
        Choice::Lang(lang) => lang,
    }
}

#[cfg(windows)]
fn os_lang() -> Lang {
    // SAFETY: takes no arguments and only reads the user's setting.
    let id = unsafe { windows_sys::Win32::Globalization::GetUserDefaultUILanguage() };
    lang_from_id(id)
}

#[cfg(not(windows))]
fn os_lang() -> Lang {
    let var = |name: &str| std::env::var(name).ok();
    lang_from_env(var("LC_ALL").as_deref(), var("LANG").as_deref())
}

/// Read each time a text is needed, so that a change in the window's Settings applies to the
/// next dialog.
pub fn current(paths: &Paths) -> Lang {
    let content = std::fs::read(paths.data_dir.join("settings.json")).ok();
    resolve(parse_choice(content.as_deref()), os_lang())
}

macro_rules! text {
    ($lang:expr, $en:expr, $ko:expr) => {
        match $lang {
            Lang::En => $en,
            Lang::Ko => $ko,
        }
    };
}

// Buttons.

pub fn btn_cancel(l: Lang) -> &'static str {
    text!(l, "Cancel", "취소")
}
pub fn btn_quit(l: Lang) -> &'static str {
    text!(l, "Quit", "종료")
}
pub fn btn_later(l: Lang) -> &'static str {
    text!(l, "Later", "나중에")
}
pub fn btn_desktop_app(l: Lang) -> &'static str {
    text!(l, "Desktop app (recommended)", "데스크톱 앱(권장)")
}
pub fn btn_kicad_plugin(l: Lang) -> &'static str {
    text!(l, "KiCad plugin", "KiCad 플러그인")
}
pub fn btn_stop_it(l: Lang) -> &'static str {
    text!(l, "Stop it", "중지")
}
pub fn stale_app_daemon(l: Lang) -> &'static str {
    text!(
        l,
        "The copperlint background program that is running was started by another copy of the desktop app, or \
         before this app was last built or installed, so the window would show its older files.",
        "실행 중인 copperlint 백그라운드 프로그램은 다른 사본의 데스크톱 앱이 시작했거나 이 앱을 마지막으로 \
         빌드 또는 설치하기 전에 시작되어, 창에 예전 파일이 표시됩니다."
    )
}

pub fn btn_switch_stop_start(l: Lang) -> &'static str {
    text!(
        l,
        "Switch: stop it and start the app's",
        "전환: 중지하고 앱의 것을 시작"
    )
}
pub fn btn_open_browser(l: Lang) -> &'static str {
    text!(l, "Open it in the browser", "브라우저에서 열기")
}
pub fn btn_switch_to_app(l: Lang) -> &'static str {
    text!(l, "Switch to the desktop app", "데스크톱 앱으로 전환")
}
pub fn btn_open_here_anyway(l: Lang) -> &'static str {
    text!(l, "Open in this app anyway", "이 앱에서 그냥 열기")
}
pub fn btn_open_anyway(l: Lang) -> &'static str {
    text!(l, "Open it anyway", "그냥 열기")
}
pub fn btn_start_again(l: Lang) -> &'static str {
    text!(l, "Start again", "다시 시작")
}
pub fn btn_install_now(l: Lang) -> &'static str {
    text!(l, "Install now", "지금 설치")
}
pub fn btn_close_and_update(l: Lang) -> &'static str {
    text!(l, "Close and update", "닫고 업데이트")
}
pub fn btn_update_next_start(l: Lang) -> &'static str {
    text!(l, "Update on next start", "다음 시작 때 업데이트")
}

// Menu.

pub fn menu_check(l: Lang) -> &'static str {
    text!(l, "Check for updates...", "업데이트 확인...")
}
pub fn menu_browser(l: Lang) -> &'static str {
    text!(l, "Open in the browser", "브라우저에서 열기")
}
pub fn menu_about(l: Lang) -> &'static str {
    text!(l, "About", "정보")
}
pub fn menu_check_on_start(l: Lang) -> &'static str {
    text!(l, "Check for updates on start", "시작할 때 업데이트 확인")
}

// Host and daemon.

pub fn host_label(l: Lang, host: &str) -> &'static str {
    match (host, l) {
        ("plugin", Lang::En) => "KiCad plugin",
        ("plugin", Lang::Ko) => "KiCad 플러그인",
        ("app", Lang::En) => "desktop app",
        ("app", Lang::Ko) => "데스크톱 앱",
        ("cli", Lang::En) => "command line",
        ("cli", Lang::Ko) => "명령줄",
        (_, Lang::En) => "older copperlint",
        (_, Lang::Ko) => "이전 버전 copperlint",
    }
}

pub fn window_title_mismatch(l: Lang, version: &str, host: &str) -> String {
    let from = host_label(l, host);
    text!(
        l,
        format!("copperlint - daemon {version} from {from}"),
        format!("copperlint - 데몬 {version} ({from}에서 시작)")
    )
}

/// The question for a daemon that does not match the setting `app`. It names the version only
/// where the versions differ.
pub fn mismatch_app(l: Lang, host: &str, version: &str, app_version: &str) -> String {
    let from = host_label(l, host);
    let same = version == app_version;
    match (l, same, host == "app") {
        (Lang::En, true, _) => format!(
            "copperlint is set to use the desktop app's background program, but the one from the {from} is running."
        ),
        (Lang::En, false, true) => format!(
            "copperlint is set to use the desktop app's background program (version {app_version}), but the running one is version {version}."
        ),
        (Lang::En, false, false) => format!(
            "copperlint is set to use the desktop app's background program (version {app_version}), but version {version} from the {from} is running."
        ),
        (Lang::Ko, true, _) => format!(
            "copperlint가 데스크톱 앱의 백그라운드 프로그램을 사용하도록 설정되어 있지만, {from}에서 시작한 프로그램이 실행 중입니다."
        ),
        (Lang::Ko, false, true) => format!(
            "copperlint가 데스크톱 앱의 백그라운드 프로그램(버전 {app_version})을 사용하도록 설정되어 있지만, 실행 중인 프로그램은 버전 {version}입니다."
        ),
        (Lang::Ko, false, false) => format!(
            "copperlint가 데스크톱 앱의 백그라운드 프로그램(버전 {app_version})을 사용하도록 설정되어 있지만, {from}에서 시작한 버전 {version}이 실행 중입니다."
        ),
    }
}

pub fn about(l: Lang, app_version: &str, daemon: &str) -> String {
    text!(
        l,
        format!(
            "copperlint {app_version}\nBackground program: {daemon}\nLicence: MIT\n\n\
             The background program is packaged with PyInstaller (GPL-2.0 with bootloader exception)."
        ),
        format!(
            "copperlint {app_version}\n백그라운드 프로그램: {daemon}\n라이선스: MIT\n\n\
             백그라운드 프로그램은 PyInstaller(부트로더 예외가 있는 GPL-2.0)로 패키징되어 있습니다."
        )
    )
}

pub fn about_daemon(l: Lang, version: &str, host: &str) -> String {
    format!("{version} ({})", host_label(l, host))
}

pub fn not_running_short(l: Lang) -> &'static str {
    text!(l, "not running", "실행 중 아님")
}

// Dialogs of the start flow.

pub fn choice_not_saved(l: Lang) -> &'static str {
    text!(
        l,
        "The choice could not be saved.",
        "선택을 저장하지 못했습니다."
    )
}

pub fn first_run(l: Lang, app_version: &str) -> String {
    text!(
        l,
        format!(
            "Which copperlint should run the background program?\n\n\
             Desktop app (recommended): the desktop app starts copperlint's background program from its \
             own copy (version {app_version}). The KiCad button, this app and AI coding tools (MCP) all \
             use it.\n\n\
             KiCad plugin: KiCad's plugin starts copperlint's background program from KiCad's plugin \
             environment (version as installed in KiCad). The app only shows its window, when the \
             versions match.\n\n\
             You can change this later in copperlint's Settings or in the copperlint status window in \
             KiCad."
        ),
        format!(
            "어느 copperlint가 백그라운드 프로그램을 실행할까요?\n\n\
             데스크톱 앱(권장): 데스크톱 앱이 자체 사본(버전 {app_version})에서 copperlint 백그라운드 \
             프로그램을 시작합니다. KiCad 버튼, 이 앱, AI 코딩 도구(MCP)가 모두 이 프로그램을 \
             사용합니다.\n\n\
             KiCad 플러그인: KiCad의 플러그인이 KiCad 플러그인 환경(KiCad에 설치된 버전)에서 \
             copperlint 백그라운드 프로그램을 시작합니다. 앱은 버전이 같을 때 창만 보여 줍니다.\n\n\
             나중에 copperlint의 설정이나 KiCad의 copperlint 상태 창에서 바꿀 수 있습니다."
        )
    )
}

pub fn stop_old_confirm(l: Lang) -> &'static str {
    text!(
        l,
        "This copperlint is older and cannot tell whether it is busy. Stop it anyway?",
        "이 copperlint는 이전 버전이라 작업 중인지 알 수 없습니다. 그래도 중지하시겠습니까?"
    )
}
pub fn no_answer_not_stopped(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint did not answer, so it was not stopped.",
        "copperlint가 응답하지 않아 중지하지 않았습니다."
    )
}
pub fn not_stopped_yet(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint has not stopped yet. Try again in a moment.",
        "copperlint가 아직 중지되지 않았습니다. 잠시 후 다시 시도하세요."
    )
}
pub fn busy(l: Lang, n: usize) -> String {
    text!(
        l,
        format!("copperlint is busy ({n} board session(s) working). Try again when it finishes."),
        format!("copperlint가 작업 중입니다(보드 세션 {n}개 작업 중). 끝난 뒤 다시 시도하세요.")
    )
}
pub fn could_not_stop(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint could not be stopped.",
        "copperlint를 중지하지 못했습니다."
    )
}
pub fn link_on_console(l: Lang) -> &'static str {
    text!(
        l,
        "The link to open copperlint was printed on the console where it runs.",
        "copperlint를 여는 링크가 실행 중인 콘솔에 출력되었습니다."
    )
}
pub fn browser_failed(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint could not open a window in the browser.",
        "copperlint가 브라우저에서 창을 열지 못했습니다."
    )
}
pub fn window_not_sent(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint did not send its window to this app.",
        "copperlint가 창을 이 앱으로 보내지 않았습니다."
    )
}
pub fn opened_in_browser_instead(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint opened in your browser instead: the running copperlint could not open it in \
         this app.",
        "실행 중인 copperlint가 이 앱에서 창을 열 수 없어 브라우저에서 열었습니다."
    )
}
pub fn no_window_try_again(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint could not open a window. Try again in a moment.",
        "copperlint가 창을 열지 못했습니다. 잠시 후 다시 시도하세요."
    )
}
pub fn no_bundled_program(l: Lang) -> &'static str {
    text!(
        l,
        "This build has no bundled background program.",
        "이 빌드에는 백그라운드 프로그램이 포함되어 있지 않습니다."
    )
}
pub fn plugin_not_running(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint is set to the KiCad plugin; start copperlint from KiCad.",
        "copperlint가 KiCad 플러그인을 사용하도록 설정되어 있습니다. KiCad에서 copperlint를 시작하세요."
    )
}
pub fn plugin_other_version(l: Lang, version: &str, host: &str, app_version: &str) -> String {
    let from = host_label(l, host);
    text!(
        l,
        format!(
            "The running copperlint is version {version} from the {from}; this app is version \
             {app_version}."
        ),
        format!(
            "실행 중인 copperlint는 {from}에서 시작한 버전 {version}이고, 이 앱은 버전 \
             {app_version}입니다."
        )
    )
}
pub fn plugin_setting_app_daemon(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint is set to the KiCad plugin, but the desktop app's background program is \
         running.",
        "copperlint가 KiCad 플러그인을 사용하도록 설정되어 있지만, 데스크톱 앱의 백그라운드 \
         프로그램이 실행 중입니다."
    )
}
pub fn daemon_stopped(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint's background program has stopped.",
        "copperlint의 백그라운드 프로그램이 중지되었습니다."
    )
}
pub fn not_running(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint is not running.",
        "copperlint가 실행 중이 아닙니다."
    )
}
pub fn program_run_failed(l: Lang, kind: &str) -> String {
    text!(
        l,
        format!("The background program could not be run ({kind})."),
        format!("백그라운드 프로그램을 실행하지 못했습니다({kind}).")
    )
}
pub fn program_not_started(l: Lang) -> &'static str {
    text!(
        l,
        "The background program did not start.",
        "백그라운드 프로그램이 시작되지 않았습니다."
    )
}
pub fn program_no_answer(l: Lang) -> &'static str {
    text!(
        l,
        "The background program did not answer within 30 seconds.",
        "백그라운드 프로그램이 30초 안에 응답하지 않았습니다."
    )
}

// Update dialogs.

pub fn update_continues(l: Lang) -> &'static str {
    text!(
        l,
        "The update continues. copperlint closes by itself once the update is installed or \
         stopped.",
        "업데이트가 계속됩니다. 업데이트가 설치되거나 중단되면 copperlint가 저절로 닫힙니다."
    )
}
pub fn update_not_configured(l: Lang) -> &'static str {
    text!(
        l,
        "Updates are not configured in this build.",
        "이 빌드에는 업데이트가 설정되어 있지 않습니다."
    )
}
pub fn up_to_date(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint is up to date.",
        "copperlint가 최신 버전입니다."
    )
}
pub fn update_available(l: Lang, version: &str, put_off: bool, notes: &str) -> String {
    match (l, put_off) {
        (Lang::En, false) => format!("copperlint {version} is available.\n\n{notes}"),
        (Lang::En, true) => format!(
            "copperlint {version} is available. You chose to install it at this start.\n\n{notes}"
        ),
        (Lang::Ko, false) => format!("copperlint {version} 업데이트가 있습니다.\n\n{notes}"),
        (Lang::Ko, true) => format!(
            "copperlint {version} 업데이트가 있습니다. 이번 시작 때 설치하도록 선택하셨습니다.\n\n{notes}"
        ),
    }
}
pub fn check_failed(l: Lang) -> &'static str {
    text!(
        l,
        "Could not check for updates.",
        "업데이트를 확인하지 못했습니다."
    )
}
pub fn release_ask(l: Lang, what: &str) -> String {
    text!(
        l,
        format!(
            "copperlint has to close this before it can update:\n\n{what}\n\nThe AI tool \
             stays open, but it loses its connection to copperlint: reconnect it (or restart \
             it) after the update."
        ),
        format!(
            "업데이트하려면 copperlint가 다음을 먼저 닫아야 합니다:\n\n{what}\n\nAI 도구는 \
             열려 있지만 copperlint와의 연결이 끊어집니다. 업데이트 후 다시 연결하거나 도구를 \
             다시 시작하세요."
        )
    )
}
pub fn update_chat_open(l: Lang) -> &'static str {
    text!(
        l,
        "A chat is open in copperlint's window, so copperlint cannot be updated now. End the chat \
         first (AI chat tab, End).",
        "copperlint 창에 채팅이 열려 있어 지금은 업데이트할 수 없습니다. 먼저 채팅을 \
         끝내세요(AI 채팅 탭, 끝내기)."
    )
}
pub fn update_ai_tool(l: Lang) -> &'static str {
    text!(
        l,
        "An AI tool is connected to copperlint (MCP), so it cannot be updated now. Close that \
         tool first.",
        "AI 도구가 copperlint(MCP)에 연결되어 있어 지금은 업데이트할 수 없습니다. 먼저 그 도구를 \
         닫으세요."
    )
}
pub fn update_not_stopped(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint could not be stopped, so it was not updated.",
        "copperlint를 중지하지 못해 업데이트하지 않았습니다."
    )
}
pub fn update_not_closed(l: Lang) -> &'static str {
    text!(
        l,
        "The connections could not be closed, so copperlint was not updated.",
        "연결을 닫지 못해 copperlint를 업데이트하지 않았습니다."
    )
}
pub fn update_in_use(l: Lang) -> &'static str {
    text!(
        l,
        "copperlint is in use, so it cannot be updated now.",
        "copperlint를 사용 중이라 지금은 업데이트할 수 없습니다."
    )
}
pub fn install_failed(l: Lang) -> &'static str {
    text!(
        l,
        "The update could not be installed.",
        "업데이트를 설치하지 못했습니다."
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn choice(json: &str) -> Choice {
        parse_choice(Some(json.as_bytes()))
    }

    #[test]
    fn choice_from_settings_file() {
        let ko = r#"{"schema":"copperlint/settings@0","values":{"window.language":"ko","x":1}}"#;
        assert_eq!(choice(ko), Choice::Lang(Lang::Ko));
        let en = ko.replace("\"ko\"", "\"en\"");
        assert_eq!(choice(&en), Choice::Lang(Lang::En));
        let auto = ko.replace("\"ko\"", "\"auto\"");
        assert_eq!(choice(&auto), Choice::Auto);
    }

    #[test]
    fn bad_files_mean_auto() {
        assert_eq!(parse_choice(None), Choice::Auto);
        assert_eq!(choice("not json"), Choice::Auto);
        assert_eq!(
            choice(r#"{"schema":"copperlint/settings@0"}"#),
            Choice::Auto
        );
        assert_eq!(
            choice(r#"{"schema":"copperlint/settings@0","values":{"window.language":"fr"}}"#),
            Choice::Auto
        );
        assert_eq!(
            choice(r#"{"schema":"copperlint/settings@0","values":{"window.language":7}}"#),
            Choice::Auto
        );
        assert_eq!(
            choice(r#"{"schema":"other@0","values":{"window.language":"ko"}}"#),
            Choice::Auto
        );
    }

    #[test]
    fn os_language() {
        assert_eq!(lang_from_id(0x0412), Lang::Ko);
        assert_eq!(lang_from_id(0x0409), Lang::En);
        assert_eq!(lang_from_id(0x0411), Lang::En);
        assert_eq!(lang_from_env(None, Some("ko_KR.UTF-8")), Lang::Ko);
        assert_eq!(lang_from_env(Some("en_US"), Some("ko_KR")), Lang::En);
        assert_eq!(lang_from_env(Some(""), Some("ko_KR")), Lang::Ko);
        assert_eq!(lang_from_env(None, None), Lang::En);
    }

    #[test]
    fn explicit_choice_beats_the_os() {
        assert_eq!(resolve(Choice::Auto, Lang::Ko), Lang::Ko);
        assert_eq!(resolve(Choice::Lang(Lang::En), Lang::Ko), Lang::En);
        assert_eq!(resolve(Choice::Lang(Lang::Ko), Lang::En), Lang::Ko);
    }

    #[test]
    fn messages_in_both_languages() {
        assert_eq!(menu_check(Lang::En), "Check for updates...");
        assert_eq!(menu_check(Lang::Ko), "업데이트 확인...");
        assert_eq!(
            busy(Lang::En, 2),
            "copperlint is busy (2 board session(s) working). Try again when it finishes."
        );
        assert!(busy(Lang::Ko, 2).contains("2개"));
        assert!(update_available(Lang::Ko, "0.3.0", true, "n").contains("0.3.0"));
        assert!(first_run(Lang::Ko, "0.2.0").contains("0.2.0"));
        assert_eq!(
            window_title_mismatch(Lang::Ko, "0.1.1", "plugin"),
            "copperlint - 데몬 0.1.1 (KiCad 플러그인에서 시작)"
        );
    }
}
