# This catalogue is used both by sync and by the trusted PR workflow.
# Only boolean choices come from the consumer. Commands are fixed argv arrays.
def catalogue:
  {
    commits: {required:true},
    "pr-metadata": {required:true},
    "shared-drift": {required:true},
    "auto-merge": {required:true, command:["_gha_templates/scripts/lint-no-auto-merge.sh", ".github/workflows"]},
    "workflow-runners": {required:true, command:["bash", "_gha_templates/scripts/check-runner-policy.sh"]},
    "artifact-retention": {required:true, command:["uv","run","--no-project","--python","python3","--script","_gha_templates/scripts/lint-artifact-retention.py"]},
    "version-downgrades": {default:true},
    "release-please": {groups:["release"], command:["bash", "_gha_templates/scripts/check-release-config.sh"]},
    dockerfile: {groups:["docker","docker-ci","rust-release-image"]},
    project: {default:false},
    ruff: {groups:["python"]}
  };

. as $config |
(.workflows // []) as $groups |
if has("lint") and (.lint | type) != "object" then error("lint must be a mapping") end |
if has("hygiene-checks") and (.["hygiene-checks"] | type) != "object" then error("invalid hygiene-checks") end |
(.lint // {}) as $flags |
($flags | keys - (catalogue | keys)) as $unknown |
if ($unknown | length) > 0 then error("Unknown lint checks: " + ($unknown|join(", "))) end |
catalogue | with_entries(
    .key as $name |
    .value as $rule |
    (if $flags | has($name) then $flags[$name]
     elif $name == "version-downgrades" and ($config["hygiene-checks"] | has($name))
     then $config["hygiene-checks"][$name]
     else ($rule.required == true or $rule.default == true or
           any($rule.groups[]?; . as $group | $groups | index($group) != null))
     end) as $enabled |
    if ($enabled | type) != "boolean" or ($rule.required and ($enabled | not))
    then error("Invalid lint setting for " + $name) end |
    .value = {enabled:$enabled, command:$rule.command}
)
