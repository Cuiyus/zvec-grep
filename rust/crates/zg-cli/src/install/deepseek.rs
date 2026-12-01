//! `DeepSeek Harness` loads its home-level Cordis patch after each profile's bundles.
//! Keep unrelated YAML (including Cordis expressions, comments and ordering) intact.
use super::{
    AgentInstallResult, AgentOptions, GUIDANCE_END, GUIDANCE_START, InstallError,
    McpInstallTransport, absolute_path, atomic_write, expand_home, guidance_block, home_dir,
    read_if_exists, remove_marked_file, resolve_atomic_target, resolve_server_url, stdio_args,
    write_marked_file,
};
use std::collections::HashSet;
use std::path::{Path, PathBuf};
use yaml_edit::{Mapping, Sequence, YamlFile, YamlNode};

const PLUGIN: &str = "@deepseek-ai/dsh-mcp-client";
const ROW_ID: &str = "zg-managed-zvec-grep-mcp";
const SERVER: &str = "zvec_grep";

pub(super) fn home() -> PathBuf {
    std::env::var("DSH_HOME")
        .ok()
        .filter(|value| !value.trim().is_empty())
        .map_or_else(
            || home_dir().join(".dsh"),
            |value| absolute_path(expand_home(&value)),
        )
}

fn field(map: &Mapping, key: &str) -> Option<String> {
    map.get(key)?.as_scalar().map(yaml_edit::Scalar::as_string)
}

fn patch_sequence(source: &str, path: &Path) -> Result<(YamlFile, Sequence), InstallError> {
    let yaml: YamlFile = source.parse().map_err(|e| {
        InstallError::Message(format!(
            "Invalid DeepSeek Harness patch {}: {e}",
            path.display()
        ))
    })?;
    let mut docs = yaml.documents();
    let seq = docs
        .next()
        .and_then(|doc| doc.as_sequence())
        .filter(|_| docs.next().is_none())
        .ok_or_else(|| {
            InstallError::Message(format!(
                "Expected a single YAML sequence of Cordis patches in {}",
                path.display()
            ))
        })?;
    drop(docs);
    if seq.values().any(|entry| entry.as_mapping().is_none()) {
        return Err(InstallError::Message(format!(
            "Expected patch entries to be mappings in {}",
            path.display()
        )));
    }
    Ok((yaml, seq))
}

// Cordis also supports plugins nested in a group, and a settings-managed server
// map in web profiles. Never overwrite a user's registration in either form.
fn conflicts(node: &YamlNode) -> bool {
    if let Some(seq) = node.as_sequence() {
        return seq.values().any(|child| conflicts(&child));
    }
    let Some(map) = node.as_mapping() else {
        return false;
    };
    if field(map, "id").as_deref() == Some(ROW_ID)
        || (field(map, "name").as_deref() == Some(PLUGIN)
            && map
                .get_mapping("config")
                .is_some_and(|cfg| field(&cfg, "serverName").as_deref() == Some(SERVER)))
        || map
            .get_mapping("servers")
            .is_some_and(|servers| servers.get(SERVER).is_some())
    {
        return true;
    }
    map.iter().any(|(_, value)| conflicts(&value))
}

struct InstalledRow {
    patch_index: usize,
    row_index: usize,
    patch: Mapping,
    rows: Sequence,
    config: Mapping,
}

fn registrations(patches: &Sequence) -> (Vec<InstalledRow>, bool) {
    let mut installed = Vec::new();
    let mut conflict = false;
    for (patch_index, node) in patches.values().enumerate() {
        let Some(patch) = node.as_mapping() else {
            continue;
        };
        for (key, field_value) in patch.iter() {
            if key != "insert" || field_value.as_sequence().is_none() {
                conflict |= conflicts(&field_value);
                continue;
            }
            let rows = field_value.as_sequence().expect("checked sequence");
            for (row_index, row) in rows.values().enumerate() {
                let owned = row.as_mapping().and_then(|map| {
                    let config = map.get_mapping("config")?;
                    (field(map, "id").as_deref() == Some(ROW_ID)
                        && field(map, "name").as_deref() == Some(PLUGIN)
                        && field(&config, "serverName").as_deref() == Some(SERVER))
                    .then_some(config)
                });
                if let Some(config) = owned {
                    installed.push(InstalledRow {
                        patch_index,
                        row_index,
                        patch: patch.clone(),
                        rows: rows.clone(),
                        config,
                    });
                } else {
                    conflict |= conflicts(&row);
                }
            }
        }
    }
    (installed, conflict)
}

fn update_config(config: &Mapping, options: &AgentOptions) -> Result<(), InstallError> {
    config.set("serverName", SERVER);
    config.set(
        "toolCallTimeoutMs",
        options.timeout_seconds.saturating_mul(1000),
    );
    match options.transport {
        McpInstallTransport::Stdio => {
            for key in ["headers", "url"] {
                config.remove(key);
            }
            config.set("transport", "stdio");
            config.set("command", options.command().as_ref());
            let args = Sequence::new();
            for arg in stdio_args(options.toolset) {
                args.push(arg);
            }
            config.set("args", args);
        }
        McpInstallTransport::Http => {
            for key in ["command", "args", "env", "cwd"] {
                config.remove(key);
            }
            config.set("transport", "streamable-http");
            config.set("url", resolve_server_url()?);
            if let Some(token) = &options.token_env {
                let headers = config.get_mapping("headers").unwrap_or_default();
                let auth: Vec<_> = headers
                    .iter()
                    .filter_map(|(k, _)| k.as_scalar().map(yaml_edit::Scalar::as_string))
                    .filter(|key| key.eq_ignore_ascii_case("authorization"))
                    .collect();
                for key in auth {
                    headers.remove(key.as_str());
                }
                headers.set("Authorization", format!("Bearer ${{credential:{token}}}"));
                config.set("headers", headers);
                config.set("expandTemplates", true);
            }
        }
    }
    Ok(())
}

fn new_patch(options: &AgentOptions) -> Result<Mapping, InstallError> {
    let config = Mapping::new();
    update_config(&config, options)?;
    let row = Mapping::new();
    row.set("id", ROW_ID);
    row.set("name", PLUGIN);
    row.set("config", config);
    let rows = Sequence::new();
    rows.push(row);
    let patch = Mapping::new();
    patch.set("insert", rows);
    Ok(patch)
}

pub(super) fn install(options: &AgentOptions) -> Result<AgentInstallResult, InstallError> {
    let home = home();
    let config = home.join("cordis.patch.yml");
    let guidance = home.join("AGENTS.md");
    let existing = read_if_exists(&config)?;
    let (yaml, patches) = patch_sequence(
        if existing.is_empty() {
            "[]\n"
        } else {
            &existing
        },
        &config,
    )?;
    let (installed, conflict) = registrations(&patches);
    if conflict || installed.len() > 1 {
        return Err(InstallError::Message(format!(
            "Conflicting {SERVER} MCP registration in {}. Rename or remove the other entry before installing DeepSeek Harness.",
            config.display()
        )));
    }
    if let Some(row) = installed.first() {
        update_config(&row.config, options)?;
    } else {
        patches.push(new_patch(options)?);
    }
    read_if_exists(&guidance)?;
    resolve_atomic_target(&guidance, &mut HashSet::new())?;
    let content = yaml.to_string();
    if content != existing {
        atomic_write(&config, &content)?;
    }
    write_marked_file(
        &guidance,
        GUIDANCE_START,
        GUIDANCE_END,
        &guidance_block("mcp__zvec_grep__", false, ""),
        true,
        None,
        None,
    )?;
    Ok(AgentInstallResult {
        config_path: Some(config),
        config_note: Some(format!("Guidance: {}", guidance.display())),
    })
}

pub(super) fn uninstall() -> Result<(), InstallError> {
    let home = home();
    let config = home.join("cordis.patch.yml");
    let existing = read_if_exists(&config)?;
    if !existing.is_empty() {
        let (yaml, patches) = patch_sequence(&existing, &config)?;
        let (installed, _) = registrations(&patches);
        if !installed.is_empty() {
            for row in installed.into_iter().rev() {
                if row.rows.len() > 1 {
                    row.rows.remove(row.row_index);
                } else if row.patch.len() == 1 {
                    patches.remove(row.patch_index);
                } else {
                    row.patch.remove("insert");
                }
            }
            // A present but empty patch document is invalid in dsh; retain an
            // empty sequence when removing the last row.
            atomic_write(&config, &yaml.to_string())?;
        }
    }
    let guidance = home.join("AGENTS.md");
    if read_if_exists(&guidance)?
        .lines()
        .any(|line| line.trim() == GUIDANCE_START)
    {
        remove_marked_file(&guidance, GUIDANCE_START, GUIDANCE_END)?;
    }
    Ok(())
}
