"""Build a test-only decoder from the pinned Rust checkout's unmodified modules."""
from pathlib import Path
import subprocess
import json
import os

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / ".local/ownfoil-rs"


def build(work):
    deps = UPSTREAM / "target/debug/deps"
    content = UPSTREAM / "ownfoil-rs/src/content"
    assert subprocess.check_output(["git", "-C", UPSTREAM, "rev-parse", "HEAD"], text=True).strip() == (
        "fadb733d1b6723d75b562579c9a7ce44d05ad01d")
    harness = work / "reference.rs"
    harness.write_text(''.join(f'#[path={json.dumps(str(content / (name + ".rs")))}] mod {name};\n'
                               for name in ("archive", "ncz")) + r'''
mod settings {
    pub struct CompressionSettings {
        pub level: i32, pub long_distance: bool, pub block_size_exponent: u32, pub threads: u32,
    }
}
fn main() -> anyhow::Result<()> {
    let args: Vec<_> = std::env::args_os().collect();
    let (mut file, members) = archive::root(std::path::Path::new(&args[1]))?;
    let mut out = std::fs::File::create_new(&args[2])?;
    archive::rebuild(&mut file, &members, &mut out, &mut |input, entry, output| {
        if let Some(base) = entry.name.strip_suffix(".ncz") {
            ncz::decompress(input, entry, output)?;
            Ok(format!("{base}.nca"))
        } else {
            archive::copy(input, entry, output)?;
            Ok(entry.name.clone())
        }
    })?;
    Ok(())
}
''')
    binary = work / "reference"
    args = [os.getenv("RUSTC", "rustc"), "--edition=2024", "-Adead_code", "-L", f"dependency={deps}"]
    for name in ("anyhow", "sha2", "structured_zstd", "nx_archive", "aes"):
        lib, = deps.glob(f"lib{name}-*.rlib")
        args.extend(["--extern", f"{name}={lib}"])
    subprocess.run([*args, harness, "-o", binary], check=True)
    return binary
