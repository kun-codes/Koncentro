use std::collections::HashSet;
use std::fs;
use std::io::{self, BufRead, Write};
use std::num::NonZeroU32;
use std::path::PathBuf;

use serde_json::{Map, Value, json};

struct Proc {
    pid: NonZeroU32,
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
            exe,
            name,
            cmdline,
        });
    }

    processes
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

fn running_natives(natives: &[String]) -> Value {
    let mut running = Map::new();
    if natives.is_empty() {
        return json!({
            "response": "running-natives",
            "natives": running,
        });
    }

    let wanted: HashSet<&str> = natives.iter().map(String::as_str).collect();
    let available = app_rummage::installed_apps();
    let processes = scan_processes();
    for (app, pids) in app_rummage::running_apps(&available, &processes) {
        let id = app.id.to_string();
        if wanted.contains(id.as_str()) {
            let pids: Vec<u32> = pids.iter().map(|pid| pid.get()).collect();
            running.insert(id, json!(pids));
        }
    }

    json!({
        "response": "running-natives",
        "natives": running,
    })
}

fn error(error: &str) -> Value {
    json!({
        "response": "error",
        "error": error,
    })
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
            let natives = match value.get("natives") {
                Some(value) => match serde_json::from_value::<Vec<String>>(value.clone()) {
                    Ok(natives) => natives,
                    Err(_) => return error("invalid_request"),
                },
                None => Vec::new(),
            };
            running_natives(&natives)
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
}
