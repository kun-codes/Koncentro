use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{self, BufRead, Write};
use std::num::NonZeroU32;
use std::path::{Path, PathBuf};

use serde_json::{Map, Value, json};

struct Proc {
    pid: NonZeroU32,
    ppid: u32,
    exe: Option<PathBuf>,
    name: String,
    cmdline: Vec<String>,
}

impl app_rummage::Process for Proc {
    fn pid(&self) -> NonZeroU32 {
        self.pid
    }

    fn executable_path(&self) -> Option<PathBuf> {
        self.exe.clone()
    }

    fn name(&self) -> &str {
        &self.name
    }

    fn cmdline(&self) -> &[String] {
        &self.cmdline
    }
}

fn read_ppid(pid: NonZeroU32) -> u32 {
    fs::read_to_string(format!("/proc/{pid}/status"))
        .ok()
        .and_then(|status| {
            status.lines().find_map(|line| {
                line.strip_prefix("PPid:")
                    .and_then(|value| value.trim().parse().ok())
            })
        })
        .unwrap_or(0)
}

fn scan_processes() -> Vec<Proc> {
    let mut processes = Vec::new();
    let entries = match fs::read_dir("/proc") {
        Ok(entries) => entries,
        Err(_) => return processes,
    };

    for entry in entries.flatten() {
        let file_name = entry.file_name();
        let Some(pid_str) = file_name.to_str() else {
            continue;
        };
        let Ok(pid) = pid_str.parse::<u32>() else {
            continue;
        };
        let Some(pid) = NonZeroU32::new(pid) else {
            continue;
        };

        let exe = fs::read_link(format!("/proc/{pid}/exe")).ok().map(|path| {
            let path = path.to_string_lossy();
            PathBuf::from(path.strip_suffix(" (deleted)").unwrap_or(&path))
        });
        let name = fs::read_to_string(format!("/proc/{pid}/comm"))
            .map(|name| name.trim().to_string())
            .unwrap_or_default();
        let cmdline = fs::read(format!("/proc/{pid}/cmdline"))
            .map(|data| {
                data.split(|byte| *byte == 0)
                    .filter(|token| !token.is_empty())
                    .map(|token| String::from_utf8_lossy(token).into_owned())
                    .collect()
            })
            .unwrap_or_default();

        processes.push(Proc {
            pid,
            ppid: read_ppid(pid),
            exe,
            name,
            cmdline,
        });
    }

    processes
}

fn read_environ(pid: NonZeroU32) -> HashMap<String, String> {
    fs::read(format!("/proc/{pid}/environ"))
        .map(|data| {
            data.split(|byte| *byte == 0)
                .filter(|entry| !entry.is_empty())
                .filter_map(|entry| {
                    let entry = String::from_utf8_lossy(entry);
                    let (key, value) = entry.split_once('=')?;
                    Some((key.to_string(), value.to_string()))
                })
                .collect()
        })
        .unwrap_or_default()
}

fn flatpak_app_id_from_info(content: &str) -> Option<String> {
    let mut in_application = false;
    for line in content.lines() {
        let line = line.trim();
        if line.starts_with('[') {
            in_application = line == "[Application]";
            continue;
        }
        if in_application && let Some(name) = line.strip_prefix("name=") {
            return Some(name.to_string());
        }
    }
    None
}

fn flatpak_app_id(pid: NonZeroU32) -> Option<String> {
    let info = fs::read_to_string(format!("/proc/{pid}/root/.flatpak-info")).ok()?;
    flatpak_app_id_from_info(&info)
}

fn resolved_path(path: &str) -> PathBuf {
    fs::canonicalize(path).unwrap_or_else(|_| PathBuf::from(path))
}

fn path_string(path: &Path) -> String {
    path.to_string_lossy().into_owned()
}

fn path_has_extension(path: &str, resolved: &Path, extension: &str) -> bool {
    path.to_lowercase().ends_with(extension)
        || path_string(resolved).to_lowercase().ends_with(extension)
}

fn snap_name(exe: &str) -> Option<&str> {
    let name = exe.strip_prefix("/snap/")?.split('/').next()?;
    if name.is_empty() || matches!(name, "bin" | "snapd") {
        None
    } else {
        Some(name)
    }
}

fn windows_to_unix(prefix: &str, windows_path: &str) -> Option<PathBuf> {
    let bytes = windows_path.as_bytes();
    if bytes.len() < 4 || bytes[1] != b':' || !matches!(bytes[2], b'\\' | b'/') {
        return None;
    }

    let drive = Path::new(prefix)
        .join("dosdevices")
        .join(windows_path.get(..2)?.to_lowercase());
    let drive = fs::canonicalize(&drive).unwrap_or(drive);
    let rest = windows_path.get(3..)?.replace('\\', "/");
    let unix_path = drive.join(rest);
    Some(fs::canonicalize(&unix_path).unwrap_or(unix_path))
}

fn installed_natives() -> Value {
    let mut apps = Map::new();
    for (id, app) in app_rummage::installed_apps() {
        apps.insert(id.to_string(), json!(app.name.to_string()));
    }
    json!({
        "response": "installed-natives",
        "apps": apps,
    })
}

fn running_native_map(natives: &[String], processes: &[Proc]) -> HashMap<String, Vec<u32>> {
    let mut running = HashMap::new();
    if natives.is_empty() {
        return running;
    }

    let wanted: HashSet<&str> = natives.iter().map(String::as_str).collect();
    let available = app_rummage::installed_apps();
    for (app, pids) in app_rummage::running_apps(&available, processes) {
        let id = app.id.to_string();
        if wanted.contains(id.as_str()) {
            running.insert(id, pids.iter().map(|pid| pid.get()).collect());
        }
    }
    running
}

fn running_natives(natives: &[String]) -> Value {
    if natives.is_empty() {
        return json!({
            "response": "running-natives",
            "natives": {},
        });
    }

    let processes = scan_processes();
    let running = running_native_map(natives, &processes);
    json!({
        "response": "running-natives",
        "natives": running,
    })
}

fn blocked_pids(target_list: &[String], own_app_id: &str) -> Value {
    if target_list.is_empty() {
        return json!({"response": "blocked-pids", "hits": []});
    }

    let processes = scan_processes();
    let native_ids: Vec<String> = target_list
        .iter()
        .filter(|target| {
            !target.starts_with("flatpak:")
                && !target.starts_with("snap:")
                && !Path::new(target).is_absolute()
        })
        .cloned()
        .collect();
    let mut hits: Vec<(String, u32)> = Vec::new();
    for (app_id, pids) in running_native_map(&native_ids, &processes) {
        for pid in pids {
            hits.push((app_id.clone(), pid));
        }
    }

    let mut flatpaks: HashMap<String, Vec<u32>> = HashMap::new();
    for proc in &processes {
        if proc.exe.is_none() || proc.name == "bwrap" {
            continue;
        }
        if let Some(app_id) = flatpak_app_id(proc.pid) {
            flatpaks.entry(app_id).or_default().push(proc.pid.get());
        }
    }

    for target in target_list {
        if let Some(app_id) = target.strip_prefix("flatpak:") {
            if app_id.is_empty() {
                continue;
            }
            if let Some(pids) = flatpaks.get(app_id) {
                for pid in pids {
                    hits.push((target.clone(), *pid));
                }
            }
            continue;
        }
        if let Some(name) = target.strip_prefix("snap:") {
            if name.is_empty() {
                continue;
            }
            for proc in &processes {
                let Some(exe) = &proc.exe else {
                    continue;
                };
                if snap_name(&path_string(exe)) == Some(name) {
                    hits.push((target.clone(), proc.pid.get()));
                }
            }
            continue;
        }
        if !Path::new(target).is_absolute() {
            continue;
        }

        let resolved = resolved_path(target);
        if path_has_extension(target, &resolved, ".appimage") {
            let resolved = path_string(&resolved);
            let mut matched = HashMap::new();
            for proc in &processes {
                if proc.exe.is_none() {
                    continue;
                }
                let environ = read_environ(proc.pid);
                if environ.get("APPIMAGE").map(String::as_str) == Some(resolved.as_str()) {
                    matched.insert(proc.pid.get(), proc.ppid);
                }
            }
            for (pid, ppid) in &matched {
                if !matched.contains_key(ppid) {
                    hits.push((target.clone(), *pid));
                }
            }
            continue;
        }
        if path_has_extension(target, &resolved, ".exe") {
            let resolved = path_string(&resolved).to_lowercase();
            for proc in &processes {
                if proc.exe.is_none() {
                    continue;
                }
                let environ = read_environ(proc.pid);
                let Some(prefix) = environ.get("WINEPREFIX").filter(|value| !value.is_empty())
                else {
                    continue;
                };
                let Some(cmdline) = proc.cmdline.first() else {
                    continue;
                };
                let Some(unix_path) = windows_to_unix(prefix, cmdline) else {
                    continue;
                };
                if path_string(&unix_path).to_lowercase() == resolved {
                    hits.push((target.clone(), proc.pid.get()));
                }
            }
            continue;
        }

        let resolved = path_string(&resolved);
        for proc in &processes {
            let Some(exe) = &proc.exe else {
                continue;
            };
            let exe = path_string(exe);
            if exe == target.as_str() || exe == resolved {
                hits.push((target.clone(), proc.pid.get()));
            }
        }
    }

    let own_pids: HashSet<u32> = flatpaks
        .get(own_app_id)
        .map(|pids| pids.iter().copied().collect())
        .unwrap_or_default();
    hits.retain(|(_, pid)| !own_pids.contains(pid));
    json!({"response": "blocked-pids", "hits": hits})
}

fn terminate(pid: i32) -> Value {
    // `kill` is called with a validated positive PID and a valid signal number
    if unsafe { libc::kill(pid, libc::SIGTERM) } == 0 {
        return json!({"response": "terminated", "pid": pid});
    }

    let error = io::Error::last_os_error();
    let kind = match error.raw_os_error() {
        Some(libc::ESRCH) => "no_such_process",
        Some(libc::EPERM) => "no_permission",
        _ => "terminate_failed",
    };
    json!({"response": "error", "error": kind, "pid": pid})
}

fn error(error: &str) -> Value {
    json!({
        "response": "error",
        "error": error,
    })
}

fn string_list(value: Option<&Value>) -> Option<Vec<String>> {
    match value {
        None => Some(Vec::new()),
        Some(value) => serde_json::from_value(value.clone()).ok(),
    }
}

fn handle_line(line: &str) -> Value {
    let value: Value = match serde_json::from_str(line) {
        Ok(value) => value,
        Err(_) => return error("invalid_json"),
    };
    let Some(request) = value.get("request").and_then(Value::as_str) else {
        return error("invalid_request");
    };

    match request {
        "ping" => json!({"response": "pong"}),
        "installed-natives" => installed_natives(),
        "running-natives" => {
            let Some(natives) = string_list(value.get("natives")) else {
                return error("invalid_request");
            };
            running_natives(&natives)
        }
        "blocked-pids" => {
            let Some(targets) = string_list(value.get("targets")) else {
                return error("invalid_request");
            };
            let Some(own_app_id) = value
                .get("own_app_id")
                .and_then(Value::as_str)
                .filter(|app_id| !app_id.is_empty())
            else {
                return error("invalid_request");
            };
            blocked_pids(&targets, own_app_id)
        }
        "terminate" => {
            let Some(pid) = value
                .get("pid")
                .and_then(Value::as_i64)
                .filter(|pid| *pid > 0 && *pid <= i32::MAX as i64)
            else {
                return error("invalid_request");
            };
            terminate(pid as i32)
        }
        _ => json!({
            "response": "error",
            "error": "unknown_request",
            "request": request,
        }),
    }
}

fn main() {
    let stdin = io::stdin();
    let mut stdout = io::stdout().lock();

    for line in stdin.lock().lines() {
        let Ok(line) = line else {
            break;
        };
        if line.trim().is_empty() {
            continue;
        }

        if writeln!(stdout, "{}", handle_line(&line))
            .and_then(|_| stdout.flush())
            .is_err()
        {
            break;
        }
    }
}

#[cfg(test)]
mod tests {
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
            handle_line(
                r#"{"request":"blocked-pids","targets":[1],"own_app_id":"org.example.App"}"#
            ),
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
            handle_line(
                r#"{"request":"blocked-pids","targets":[],"own_app_id":"org.example.App"}"#
            ),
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
}
