# Tenmin Desktop GUI Design

## Summary

Add a local macOS desktop GUI for the first useful workflow:

1. discover and open a Tenmin project;
2. create a project;
3. register a source video and optional SRT;
4. run selected pipeline stages for one episode;
5. stop a run, inspect progress/logs, and open generated artifacts.

The first version uses PySide6/Qt and calls the existing Python pipeline directly. It does not introduce a web service, remote access, an additional database, or macOS application packaging.

## Goals

- Replace the common CLI workflow for project creation and one-episode production.
- Keep `tenmin` CLI commands available for advanced operations.
- Present projects and episodes in a two-pane desktop workspace.
- Reuse existing `ProjectConfig`, `run_pipeline`, `register_episode`, `importer`, progress, artifact, and pipeline-error behavior.
- Keep YAML and generated files as the source of truth.
- Preserve completed artifacts when a run is stopped or fails.

## Non-goals

- Remote or multi-user access.
- Editing every project configuration field in a custom form.
- Replacing advanced CLI-only workflows.
- A custom pipeline engine or duplicate stage implementation.
- Persistent recovery of an already-running async task after application restart.
- Building a `.app` or `.dmg`.

## Approved UX

### Projects

The application scans `work/*/project.yaml` under the repository root and shows matching projects as cards.

Project actions:

- open;
- create;
- move to macOS Trash with confirmation.

Moving a project does not delete its directory immediately. The interface removes it from discovery after the move succeeds.

### Project details

The project detail screen is episode-first:

- episode list is the default view;
- each episode card shows episode number, source status, latest run state, failure summary, and available artifact actions;
- project settings and logs remain accessible from the project screen.

### Create project wizard

The wizard collects only:

- `slug`;
- display name/show name;
- source language;
- target language;
- default LLM provider/model;
- default TTS voice/rate.

The wizard creates the project through the existing project-template behavior and leaves `episodes` empty. It does not synthesize example episode entries.

### Episode registration

The episode view supports:

- selecting a source video;
- optionally selecting an SRT;
- batch directory import;
- reusing the existing importer ambiguity and duplicate rules;
- writing episode sources through existing registration logic.

No source video is copied into `work/`; the project records the source path and, if supplied, the SRT may follow existing SRT registration behavior.

### Run controls

The run panel provides:

- episode selection;
- stage checkboxes;
- force-rerun toggle;
- start button;
- stop button.

Only one task may run globally. A second project remains available for read-only browsing while the task runs. Starting a task while one is active is disabled or rejected.

### Configuration

A common-config form exposes:

- LLM provider/model;
- voice;
- speech rate;
- OCR/hardsub enabled;
- subtitle style fields that already exist in the model.

Advanced or unsupported fields use an “Open project YAML” action rather than an incomplete custom form. GUI writes must preserve comments and unrelated fields using the existing round-trip YAML conventions.

### Artifacts

Episode cards expose direct open actions for:

- rendered MP4;
- subtitle output;
- narration/script text;
- content-check report, when available.

Artifact buttons appear only when the corresponding file exists. The UI does not infer a successful check from an old report.

### Logs

The default view shows the current stage summary and recent log lines. A complete log can be expanded.

Logs are appended to a project-local GUI log file. This first version does not create a separate SQLite database or central task database.

## Architecture

The GUI is isolated into modules without reimplementing pipeline behavior:

- `tenmin/gui/app.py`: Qt application lifecycle and top-level window ownership.
- `tenmin/gui/main_window.py`: project navigation and project switching.
- `tenmin/gui/project_dialog.py`: project creation wizard.
- `tenmin/gui/project_store.py`: project discovery, YAML loading, and project deletion/move integration.
- `tenmin/gui/episode_service.py`: episode registration and batch import adapters.
- `tenmin/gui/pipeline_worker.py`: background execution and Qt signal bridge.
- `tenmin/gui/artifacts.py`: episode artifact discovery and OS-open helpers.
- `tenmin/gui/widgets/`: project cards, episode cards, run panel, log panel, and config form.

The GUI uses a QThread or equivalent Qt worker boundary. The worker invokes `asyncio.run(run_pipeline(...))` and forwards existing `ProgressReporter` events. Provider and engine construction remains in the existing pipeline/CLI integration, not in widgets.

PySide6 is added as a runtime dependency in this repository. It is not packaged or downloaded by the first version.

## Data flow

### Project discovery

1. Resolve the repository root/work directory.
2. Scan immediate `work/` child directories.
3. Load only directories containing a valid `project.yaml`.
4. Invalid projects appear as discovery errors or are omitted with a visible message.
5. The project list is refreshed after create, register, import, delete, and external-file changes.

### Project creation

1. Validate the slug and wizard fields.
2. Reuse `build_project_template(slug)` or the equivalent existing init behavior.
3. Apply the wizard fields to the project model/payload.
4. Atomically create `work/<slug>/project.yaml` and existing init directories.
5. Reload and open the project.

### Episode execution

1. Validate that the project and selected episode exist.
2. Register or import sources before starting a worker.
3. Build providers/engines using existing pipeline rules.
4. Run `run_pipeline` in the worker with episode, stage, and force options.
5. Translate `stage_start`, `stage_skip`, `stage_done`, `substep`, and batch episode callbacks into Qt signals.
6. Append structured and human-readable log lines to the project-local log.
7. Reload episode and artifact state at the end of the run.

## Cancellation

Stopping a task:

- cancels only the active worker/task;
- does not recursively delete that run's completed artifacts;
- leaves the episode in a failed/stopped state;
- leaves mtime/config stamps and cache decisions to the existing pipeline;
- does not cancel or alter any other project task because only one task is allowed.

The application should prefer cooperative cancellation when the pipeline supports it. A worker termination fallback is allowed only for the active worker and must not modify unrelated project state.

## Error handling

The GUI:

- validates API key availability, source paths, project YAML, and selected episode before starting;
- maps existing pipeline exceptions to actionable Chinese UI messages;
- reuses `PIPELINE_ERRORS` semantics instead of defining a second exception taxonomy;
- keeps successful episodes and artifacts after batch failures;
- marks failed episodes and permits individual reruns;
- only stops a batch for blocking project/config/provider construction errors;
- does not interpret an old report as success for the current run.

Unknown runtime exceptions must not be swallowed by the UI; they are logged and surfaced with enough context to report or retry.

## Key and secret handling

The GUI does not store API keys:

- provider resolution continues to read `.env` and `TENMIN_*` environment variables;
- the UI may show that a provider is configured or missing;
- the UI must never prompt for, render in logs, or persist a secret value.

## Persistence

No GUI-specific database is introduced.

Persistent source-of-truth locations:

- `work/<slug>/project.yaml`;
- existing pipeline artifact directories;
- existing pipeline stamp/config/artifact files;
- `work/<slug>/gui.log` or a documented equivalent project-local GUI log.

Application window preferences may use the Qt platform's local settings store. They must not duplicate project or episode state.

## Testing

### Unit tests

- project discovery, create, load, invalid-YAML, and deletion/move adapter behavior;
- project and episode configuration updates without mutating unrelated YAML fields;
- worker lifecycle: progress, log, stop, success, and failure;
- global one-task lock;
- batch success/failure episode state;
- artifact path discovery;
- episode registration/import adapter behavior.

### Qt tests

- project cards and project switching;
- episode cards and source status;
- run controls;
- stop and rerun states;
- recent/full log display;
- artifact open buttons;
- wizard field collection;
- common-config partial writes.

Tests must not launch real LLM/TTS/network services. Fake providers and `run_pipeline` seams remain injectable.

### Acceptance

A local end-to-end smoke test is complete when the GUI can:

1. scan or create a project;
2. register one episode with a video and optional SRT;
3. run a selected stage set;
4. observe stage progress and logs;
5. stop and rerun safely;
6. open the rendered MP4 or existing stage artifacts.
