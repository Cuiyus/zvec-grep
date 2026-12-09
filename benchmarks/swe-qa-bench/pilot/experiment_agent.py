"""Identical Harbor agent and trace collection in both arms of the pilot."""

import shlex
from pathlib import Path

from zg_bench.agents.zvec_opencode import ZvecOpenCode


QUERY_PARTS = """
SELECT session_id, message_id, id, data
FROM part
WHERE json_extract(data, '$.type') = 'tool'
  AND lower(json_extract(data, '$.tool')) GLOB '*zvec_grep*search'
ORDER BY time_created, id
""".strip()


ATTACH_FULL_OUTPUT = """
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const base = path.join(process.env.XDG_DATA_HOME || path.join(os.homedir(), '.local/share'),
                       'opencode/tool-output');
const rows = JSON.parse(fs.readFileSync(0, 'utf8'));
for (const row of rows) {
  const part = typeof row.data === 'string' ? JSON.parse(row.data) : row.data;
  const metadata = part.state?.metadata;
  const file = metadata?.outputPath;
  if (!metadata?.truncated || typeof file !== 'string' ||
      path.dirname(file) !== base || !/^tool_[a-zA-Z0-9]+$/.test(path.basename(file))) continue;
  try {
    if (fs.realpathSync(file) === file && fs.statSync(file).size <= 8 * 1024 * 1024)
      row.full_output = fs.readFileSync(file, 'utf8');
  } catch (err) { if (err.code !== 'ENOENT') throw err; }
}
process.stdout.write(JSON.stringify(rows));
""".strip()


class Control(ZvecOpenCode):
    def trial_instruction(self, instruction):
        return instruction

    async def run(self, instruction, environment, context):
        try:
            await super().run(self.trial_instruction(instruction), environment, context)
        finally:
            destination = "/logs/agent/zg-search-parts.json"
            await self.exec_as_agent(
                environment,
                command=(
                    f"set -e; . ~/.nvm/nvm.sh; opencode db {shlex.quote(QUERY_PARTS)} "
                    f"--format json > {destination}.rows && "
                    f"node -e {shlex.quote(ATTACH_FULL_OUTPUT)} < {destination}.rows "
                    f"> {destination}.tmp && mv {destination}.tmp {destination}"
                ),
                timeout_sec=45,
            )


class Treatment(Control):
    def trial_instruction(self, instruction):
        prompt = Path(__file__).with_name("treatment-prompt.txt").read_text().strip()
        return f"{instruction.rstrip()}\n\n{prompt}"
