use super::*;

#[test]
fn ping_returns_pong() {
    assert_eq!(
        handle_line(r#"{"request":"ping"}"#),
        json!({"response": "pong"})
    );
}

#[test]
fn invalid_json_returns_an_error() {
    assert_eq!(handle_line("not json"), error("invalid_json"));
}

#[test]
fn missing_request_returns_an_error() {
    assert_eq!(handle_line("{}"), error("invalid_request"));
}

#[test]
fn unknown_request_returns_an_error() {
    assert_eq!(
        handle_line(r#"{"request":"unknown"}"#),
        json!({"response": "error", "error": "unknown_request", "request": "unknown"})
    );
}

#[test]
fn invalid_native_ids_return_an_error() {
    assert_eq!(
        handle_line(r#"{"request":"running-natives","natives":[1]}"#),
        error("invalid_request")
    );
}

#[test]
fn empty_native_ids_return_an_empty_map() {
    assert_eq!(
        handle_line(r#"{"request":"running-natives","natives":[]}"#),
        json!({"response": "running-natives", "natives": {}})
    );
}

#[test]
fn installed_natives_returns_an_object() {
    let response = handle_line(r#"{"request":"installed-natives"}"#);
    assert_eq!(response["response"], "installed-natives");
    assert!(response["apps"].is_object());
}

#[test]
fn blocked_pids_validates_its_request() {
    assert_eq!(
        handle_line(r#"{"request":"blocked-pids","targets":[1],"own_app_id":"org.example.App"}"#),
        error("invalid_request")
    );
    assert_eq!(
        handle_line(r#"{"request":"blocked-pids","targets":[]}"#),
        error("invalid_request")
    );
}

#[test]
fn empty_blocked_targets_return_no_hits() {
    assert_eq!(
        handle_line(r#"{"request":"blocked-pids","targets":[],"own_app_id":"org.example.App"}"#),
        json!({"response": "blocked-pids", "hits": []})
    );
}

#[test]
fn invalid_terminate_pid_returns_an_error() {
    assert_eq!(
        handle_line(r#"{"request":"terminate","pid":0}"#),
        error("invalid_request")
    );
}

#[test]
fn snap_matching_uses_the_name_and_skips_infrastructure() {
    assert_eq!(
        snap_name("/snap/firefox/123/usr/bin/firefox"),
        Some("firefox")
    );
    assert_eq!(snap_name("/snap/bin/firefox"), None);
    assert_eq!(snap_name("/snap/snapd/123/usr/lib/snapd/snapd"), None);
    assert_eq!(snap_name("/usr/bin/firefox"), None);
}

#[test]
fn flatpak_info_parser_reads_the_application_name() {
    let info = "[Application]\nname=org.example.App\nruntime=org.kde.Platform\n\n[Instance]\napp-path=/tmp/app\n";
    assert_eq!(
        flatpak_app_id_from_info(info),
        Some("org.example.App".to_string())
    );
    assert_eq!(
        flatpak_app_id_from_info("[Instance]\nname=Wrong.Section\n"),
        None
    );
}

#[test]
fn windows_path_validation_rejects_non_windows_paths() {
    assert_eq!(windows_to_unix("/tmp/prefix", "/usr/bin/app"), None);
    assert_eq!(windows_to_unix("/tmp/prefix", "C:app"), None);
}
