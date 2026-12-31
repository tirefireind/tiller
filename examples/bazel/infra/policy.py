"""Policy every release in this workspace shares."""


def house_pipeline():
    return [
        set_recommended_labels,
        enable_reloader,
        inject_pull_secrets({"registry.example.com": "registry-pull-secret"}),
    ]
