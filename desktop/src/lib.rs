//! Logic of the copperlint desktop shell. Nothing here creates a window or a dialog.

pub mod argv;
pub mod client;
pub mod decide;
pub mod files;
pub mod guard;
pub mod i18n;
pub mod log;
pub mod loopback;
pub mod update;

/// The app's version; equal to the package version (checked by build.rs).
pub const APP_VERSION: &str = env!("CARGO_PKG_VERSION");
