use std::fs;
use std::path::Path;
use std::process::{Command, Output};
use tempfile::tempdir;

fn run(home: &Path, args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_zg"))
        .args(args)
        .arg("--yes")
        .env("HOME", home)
        .env("USERPROFILE", home)
        .env("DSH_HOME", home.join("dsh"))
        .env("ZVEC_GREP_HOME", home.join("zg"))
        .env("ZVEC_GREP_SERVER_URL", "http://127.0.0.1:17999/mcp")
        .env("ZVEC_GREP_INSTALL_SKIP_SERVER", "1")
        .output()
        .expect("run zg")
}

fn ok(home: &Path, args: &[&str]) {
    let output = run(home, args);
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
}

#[test]
fn preserves_user_yaml_and_instructions_across_aliases_and_transports() {
    let temp = tempdir().unwrap();
    let home = temp.path();
    let dsh = home.join("dsh");
    fs::create_dir(&dsh).unwrap();
    let patch = dsh.join("cordis.patch.yml");
    let guidance = dsh.join("AGENTS.md");
    let original =
        "# my settings\n- id: example\n  config:\n    value: !!js env.EXAMPLE # expression\n";
    fs::write(&patch, original).unwrap();
    fs::write(&guidance, "My instruction.\n").unwrap();
    let install = [
        "--install",
        "--target",
        "dsh",
        "--mcp-transport",
        "http",
        "--mcp-tool-timeout",
        "77",
        "--mcp-token-env",
        "MY_API_TOKEN",
    ];
    ok(home, &install);
    let installed = fs::read_to_string(&patch).unwrap();
    assert!(installed.contains(original));
    for value in [
        "streamable-http",
        "77000",
        "${credential:MY_API_TOKEN}",
        "http://127.0.0.1:17999/mcp",
    ] {
        assert!(installed.contains(value), "{installed}");
    }
    ok(home, &install);
    assert_eq!(installed, fs::read_to_string(&patch).unwrap());
    assert!(
        fs::read_to_string(&guidance)
            .unwrap()
            .contains("mcp__zvec_grep__zvec_grep_search")
    );
    ok(
        home,
        &[
            "--install",
            "--target",
            "deepseek-harness",
            "--mcp-toolset",
            "full",
        ],
    );
    let stdio = fs::read_to_string(&patch).unwrap();
    assert!(stdio.contains("--stdio") && stdio.contains("--mcp-toolset"));
    assert!(!stdio.contains("streamable-http") && !stdio.contains("MY_API_TOKEN"));
    for _ in 0..2 {
        ok(home, &["--uninstall", "--target", "deepseek"]);
        assert_eq!(fs::read_to_string(&patch).unwrap(), original);
        assert_eq!(fs::read_to_string(&guidance).unwrap(), "My instruction.\n");
    }
}

#[test]
fn keeps_flow_sequences_and_rejects_unowned_servers_or_invalid_yaml() {
    let tmp = tempdir().unwrap();
    let home = tmp.path();
    fs::create_dir(home.join("dsh")).unwrap();
    let path = home.join("dsh/cordis.patch.yml");
    for original in ["[]\n", "[{id: other, disabled: true}]\n"] {
        fs::write(&path, original).unwrap();
        ok(home, &["--install", "--target", "deepseek"]);
        ok(home, &["--uninstall", "--target", "deepseek"]);
        assert_eq!(fs::read_to_string(&path).unwrap(), original);
    }
    for source in [
        "some: other config\n",
        "[:\n",
        "- insert:\n    - id: manual-mcp\n      name: '@deepseek-ai/dsh-mcp-client'\n      config: {serverName: zvec_grep}\n",
    ] {
        fs::write(&path, source).unwrap();
        assert!(
            !run(home, &["--install", "--target", "deepseek"])
                .status
                .success()
        );
        assert_eq!(fs::read_to_string(&path).unwrap(), source);
    }
}
