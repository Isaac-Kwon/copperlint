//! Native dialogs, shown from Rust only. Web content has no way to open one through the shell.

use rfd::{MessageButtons, MessageDialog, MessageDialogResult, MessageLevel};
use tauri::{AppHandle, Manager};

fn dialog(app: &AppHandle, text: &str) -> MessageDialog {
    let dialog = MessageDialog::new()
        .set_level(MessageLevel::Info)
        .set_title("copperlint")
        .set_description(text);
    match app.webview_windows().values().next() {
        Some(window) => dialog.set_parent(window),
        None => dialog,
    }
}

/// A message with one OK button.
pub fn info(app: &AppHandle, text: &str) {
    dialog(app, text).set_buttons(MessageButtons::Ok).show();
}

/// Two buttons. `true` only when the first one was pressed.
pub fn confirm(app: &AppHandle, text: &str, yes: &str, no: &str) -> bool {
    let result = dialog(app, text)
        .set_buttons(MessageButtons::OkCancelCustom(yes.into(), no.into()))
        .show();
    matches!(result, MessageDialogResult::Custom(label) if label == yes)
}

/// Three buttons. `Some(0)` or `Some(1)` for the first two; `None` for the third or closing.
pub fn choose(app: &AppHandle, text: &str, labels: [&str; 3]) -> Option<usize> {
    let [first, second, third] = labels;
    let buttons = MessageButtons::YesNoCancelCustom(first.into(), second.into(), third.into());
    match dialog(app, text).set_buttons(buttons).show() {
        MessageDialogResult::Custom(label) if label == first => Some(0),
        MessageDialogResult::Custom(label) if label == second => Some(1),
        _ => None,
    }
}
