# Safety

flame-mcp lets an AI assistant change a Flame project. This page describes the promises the server makes when it does, how to undo a change, what it cannot undo, and how to read a result that went wrong.

For the parts that make these promises work (bridge, journal, checkpoints), see [How it works](architecture.md). For every operation and its effect and undo class, see the [operation index](ops.md).

The Flame behavior described on this page was measured on macOS with Flame 2025.2.4. The end-to-end tests also passed on Flame 2026.2.3, but the individual measurements were not repeated there unless a statement names 2026.2.3. Statements about the server's own rules, such as the policy and how long files are kept, come from its code. See [Tested range](#tested-range).

## The promises

1. **Read before write, never guess.** An operation reads its target before it writes, and it does not guess a name, an index or a value.
2. **Write, then read back.** After a write, the operation reads the target again and judges the result from what it reads. It does not trust the return value of a Flame call. Several Flame calls raise no error and change nothing, and some return `False` after they worked.
3. **Undo with `journal.revert`, and only with it.** Every write that can be undone returns a `journal` field with a group id. `journal.revert(group)` puts the change back.
4. **Stop on doubt.** If the state is not what a revert or a write expects, the server refuses and reports the current state. It does not overwrite someone else's change.
5. **A closed set of operations, with one switch-gated exception.** The assistant gets named operations. `eval.run`, which runs free-form Python, is off unless you set `FLAME_MCP_ENABLE_EVAL=1`. With `FLAME_MCP_READONLY=1`, the server refuses every operation that is not a plain read, and it refuses every `eval.run` call, so the server does not change the contents of the project. A read operation whose selector names a closed library opens that library and closes it again. See [Free-form Python](#free-form-python-evalrun).

A write passes through these steps. A step that fails ends the call before the next one starts.

```text
value writes (rename, set_attributes ...)

  read current value -> record intent -> write only if the value -> read back -> record outcome
                        (before writing)   is still the one read      and judge

checkpointed writes (segment.trim, node.create, batch.load_setup ...)

  save checkpoint -> record intent -> run -> read fingerprint -> record outcome
  (copy or file)     (before running)                            (journal.revert restores
                                                                  the checkpoint)
```

## Why you must not press Ctrl+Z

Do not undo with Ctrl+Z in Flame. Use `journal.revert`.

* Flame has one Undo stack, and it is shared with the person at the keyboard. Ctrl+Z removes the last thing on the stack, not the last thing the server did.
* Writes made with `PyAttribute.set_value` may not be put on that stack. `desktop.rename` and every `*.set_attributes` operation write this way. Two cases were measured on Flame 2025.2.4. After a rename of a reel on the Desktop, Ctrl+Z removed an earlier, unrelated operation (the one made just before the rename). The same happened after a write to a Batch node attribute.
* The journal does not know about a Ctrl+Z. After one, a later `journal.revert` can fail with `CONFLICT` or report `alreadyGone`.
* For these reasons, the server never uses Flame's Undo (take a write back with `journal.revert`), and `eval.run` refuses code that calls `execute_shortcut`, which can send Undo.

## Effect and undo classes

Every operation declares two labels. Both appear in `flame_catalog` and in [ops.md](ops.md), which lists the pair for each operation.

### Effect

The effect says what the operation does to the project. The read-only policy and the effect filter use it ([Policy](#policy)).

| effect | meaning |
| --- | --- |
| `read` | Changes nothing itself. |
| `reversible` | Changes something that already exists. |
| `create` | Creates something new: an object in the project, a file, or a render's output. |
| `destructive` | Deletes or replaces something that exists. |

`eval.run` and `plan.run` carry the effect `read`, but they can run writes. `eval.run` is available only when you turn it on ([Free-form Python](#free-form-python-evalrun)). Once it is on, it can write when the call declares `destructive`, and it can also write when a call that declares `read` gets its code past [the check before sending](#the-check-before-sending), which reads names and not behavior. `plan.run` writes through its steps, and each step goes through the normal policy.

#### Calls that count as destructive

An operation keeps the effect it declares. A call to some operations counts as `destructive` for `FLAME_MCP_ALLOW_EFFECTS` when it carries a flag that replaces something that exists:

| call | flag |
| --- | --- |
| `batch.save_setup`, `node.save_setup`, `segment.effect_save_setup` | `overwrite=true` |
| `batch.iterate` | `overwrite=true` |
| `render.batch` | `allow_overwrite=true` |

If `destructive` is not in `FLAME_MCP_ALLOW_EFFECTS`, the server refuses such a call with `POLICY_DENIED` before it runs anything. This holds for a step of `plan.run` too. The operation's `effect` in `flame_catalog` does not change.

`overwrite=true` on `action.write_shape` is not in this table. It replaces the points of a mask inside the project, not a file, and `journal.revert` brings the old points back from the checkpoint. The call stays `reversible`.

### Undo

The undo class says how `journal.revert` undoes the operation.

| undo | what `journal.revert` does |
| --- | --- |
| `none` | Nothing in the project to put back. The operation changes nothing, or it writes only files or stash copies. |
| `value` | Puts the previous value back, deletes what the call made, or puts the thing back where it was. |
| `checkpoint` | Restores the checkpoint taken before the call. |
| `unsupported` | The operation cannot be undone. `journal.revert` does not reverse it. |

### What each undo class restores

**`value`.** The server records what the call changed or made. `journal.revert` puts it back only while the thing is still as the call left it; otherwise it stops with `CONFLICT` and changes nothing. There are three forms. A write of attribute values puts the earlier values back. An operation that makes something (a copy, an import, a duplicate, a library, reel, Batch group or sequence) deletes what it made. An operation that moves, reorders or deletes things puts them back, and the restored things get new uids and go to the end of their parent. Which operation uses which form, and what it needs to still hold, is in the operation's description (`flame_catalog`) and in the [operation index](ops.md).

**How `desktop.reformat` runs.** One Flame call reads every target, and every refusal is decided from that read, before anything is copied or written. In place, the clips that need a write are copied into the stash, ten to a call, and each copy is recorded as a checkpoint as soon as its call answers; if a copy does not have the format of its clip, the call stops before it writes anything. Then each clip gets an intent, one Flame call and an outcome of its own, all in one journal group. Flame first checks that the clip still has the fingerprint and the format that were read (else `CONFLICT` for that clip), then reformats, then changes the start frame if one was asked for, and the clip is judged by reading it back, not by Flame's answer. A Flame call that ends without an answer stops the call at that clip, and the server refuses writes until `journal.check` has read Flame again. `PyClip.reformat` gives the clip a new uid and wiretap id (measured on Flame 2025.2.4), so the Flame call reads the clip again after the write: `result.reformatted[].to` and the journal's `created` hold that new uid and selector, and the outcome records `replacedUid` -> `targetUid`, which `journal.revert` and `journal.check` follow. A write that ended without an answer has no outcome; `journal.check` then takes the one entry of the clip's reel that was not there before the call and has the clip's name for the reformatted clip, and does not guess (`diverged`) when there are two. The fingerprint does not see a clip's format (width, height, bit depth, ratio, scan mode, frame rate, start frame), so `desktop.reformat` also records the format it left. `journal.revert` reads the clip's format first and stops with `CONFLICT`, restoring nothing, if it is not the recorded one, for example because the clip was reformatted again. `force=true` overrides this check, and the override is journaled. After a restore, the server reads the restored clip's format back and reports it (`result.restored[].format`). With `duplicate=true`, `journal.revert` deletes the copy instead, under the same two rules.

**`checkpoint` for a Batch group.** Before the write, the server saves the group's setup to a file (`batch.checkpoint`) and records the group's fingerprint. `journal.revert` loads that setup again, but only while the group's fingerprint is still the one the call left. The fingerprint covers the nodes, their wiring and the inner nodes of Action, Image and GMask Tracer nodes. It does not see reels, shelf reels, iterations, attribute values or node positions.

**`checkpoint` for a sequence.** Before the write, the server copies the whole sequence into a stash reel in the checkpoint library ([Environment variables](#environment-variables)). `journal.revert` restores that copy, but only while the sequence's fingerprint is still the one the call left. The fingerprint covers versions, tracks, segments and the effects on segments.

A restored sequence is a copy. It has a new uid and a new wiretap id, and it sits at the end of its reel. The edited sequence is moved into the stash first, so a restore can itself be undone. The result gives the new selector in `result.restored.selector`.

**`unsupported`.** See [What cannot be undone](#what-cannot-be-undone).

**`none`.** The operation changes nothing in the project, or it writes only a file or a stash copy.

### Plans

`plan.run` runs several steps in one call. The whole plan is checked first, and if any step is invalid, nothing runs. All writes in a plan share one journal group, so one `journal.revert` puts them all back. If a plan holds writes to a sequence, it becomes one checkpointed write on that sequence: one copy and one restore for the whole plan. A plan that holds Batch writes (`node.create`, `node.connect`, `action.create_node`, `batch.create_reel` and the other Batch writes that run behind a checkpoint, except those that write outside a Batch setup) works the same way on one Batch group: one saved setup and one restore. That restore is a Batch restore, so it brings the same side effects (new uids for the clips in the group's reels, `result.timelineFxLost`). Shelf reels and iterations are outside a Batch setup and are never put back, so a plan refuses `batch.iterate`, `batch.create_shelf_reel` and a `batch.add_clips` step into a shelf reel. A plan cannot mix writes to a sequence, to a Batch group, or to two groups.

Some operations cannot be a step of a plan, for example `render.batch`, `render.clip`, `project.save`, `desktop.delete`, `desktop.reformat`, `desktop.arrange`, `desktop.reorder`, `batch.delete`, `desktop.sync_record_tc`, `mediahub.import`, `segment.create_connection`, `segment.remove_connection`, `segment.sync_connections`, `batch.iterate` and `batch.create_shelf_reel`. The server refuses them before it runs anything. Call them on their own.

### Loops that write

`plan.for_each` runs the same steps for each item of a list, one item after another. The server holds the loop and sends Flame one operation at a time, so every write is journaled and checked like a call of its own. All the steps of every item are checked before anything runs; one invalid step and nothing runs.

* **Confirmation.** A loop of reads runs in one call. A loop with a write step runs in two. The first call, `dry_run=true`, reads the list, writes nothing and leaves no journal record. It returns the keys, the first item with its arguments filled in, the steps that rewrite or cannot be put back (`result.review`) and a digest. The assistant is told to show this list to you and wait for your answer. The second call repeats the same arguments with `approve=<digest>`. The server reads the list again, and if the digest differs it runs nothing and returns the new list. No argument turns the confirmation off.
* **An approval works once.** After a run has started with a digest, the same digest is refused. The use is written in the journal (the loop's parent group names the digest), so a restart of the server does not give it back. It is forgotten only when the journal file that holds it is removed with the other old journal files.
* **Unattended mode.** `FLAME_MCP_LOOP_UNATTENDED=1`, set by you in the server's environment, lets a loop run in one call when every step can be put back by its own revert (value writes, checkpointed Timeline and Batch writes, and operations such as `desktop.copy`, `desktop.create`, `desktop.move`, `library.create` and `timeline.create_sequence`). A loop that holds a step which rewrites or deletes what is there (`desktop.delete`, `desktop.reformat`, `batch.load_setup`, `journal.restore_checkpoint`) or one that makes output that cannot be put back (`render.batch`, `render.clip`, `render.export`, `render.still`, `batch.iterate`, `batch.create_shelf_reel`) still needs `approve` in this mode.
* **No overwriting.** `allow_overwrite`, `force` and `overwrite` set to true are refused in a loop in every mode, also when a reference brings the value in, because what they overwrite cannot be put back. `batch.delete`, `journal.purge_checkpoints`, `journal.revert`, the segment connection writes, `project.save`, `eval.run` and the `plan.*` operations are never loop steps. `on_error='continue'` is refused for a loop that writes.
* **Stopping.** A loop that writes stops at the first failed item. A write that ends without an answer (`TIMEOUT`, `BRIDGE_LOST`, `BRIDGE_UNAVAILABLE`) stops it too: that item is `unknown`, and the server refuses writes until `journal.check` has run. To go on, run the loop again with `only` naming the keys that are left, through `dry_run` and `approve`. Nothing is retried on its own. The limits (`FLAME_MCP_LOOP_MAX_ITEMS`, `FLAME_MCP_LOOP_MAX_STEPS`, `FLAME_MCP_LOOP_BUDGET_S`) are in the [configuration table of the README](../README.md#configuration); a call beyond the first two is refused before anything runs, and when the time budget is used up the loop stops between two items and reports the rest.
* **Reverting.** The loop has one parent journal group (`result.group`). `journal.revert` on it puts the items back, newest first, each by the revert of its own kind. It stops at the first child that cannot be put back (`CONFLICT`, for example) and reports how far it got and what is left; calling it again goes on from there. Nothing is forced on its own. `journal.revert` on one child group puts back that item or step only. If a child still has an intent with no outcome (a write that ended without an answer), `journal.revert` on the parent is refused with `PRECONDITION_UNMET` and puts nothing back; run `journal.check` on the parent group first, then revert again.
* **What stays.** Output that cannot be put back is not touched by the revert and is listed in `result.kept`: rendered files and clips, `batch.iterate` iterations and shelf reels made by `batch.create_shelf_reel`. A child that applied nothing is skipped.

## What cannot be undone

`journal.revert` does not reverse the following. Each operation's description in `flame_catalog` says which of them apply.

* **Render output.** `render.batch` writes files to disk and puts clips into the shelf reel `Batch Renders`. When a Render node's destination is a Desktop reel group, its clips go into a reel of that reel group instead. They stay. The server has no operation to stop a render. With `nodes`, `render.batch` bypasses the other output nodes while it runs and takes the bypass off at the end, also when the render fails. `result.bypassNotRestored` names a node where that did not work. If the answer never came, `journal.check` says what is still bypassed. Someone may have bypassed it after the render, so `journal.revert` of the group takes it off only with `force=true`. A second `render.batch` is refused while one runs. By default, `render.batch` refuses to start when `render.plan` reports one or more `existingPlannedFiles` (files that a valid Write File node would replace). It returns `PRECONDITION_UNMET` with the problem `would_overwrite`. Pass `allow_overwrite=true` to render over those files. The same finding appears in `summary.wouldRefuse` of `render.plan`. `render.clip` renders the Timeline FX of a clip or sequence. The rendered result stays rendered: `PyClip.flush_renders` does not make `is_rendered()` read false again. A later restore of a Batch setup drops the Timeline FX of a reel clip that was changed inside the group, a render included (`result.timelineFxLost` of that restore names them).
* **A project save.** `project.save` saves the project like Ctrl+S (`PyWorkspace.commit()`). This server has no op that moves the saved point back. The server records nothing in the journal for it and does not read the save back, so the call is `ok` when it returns without an exception and `result.readBackDecisive` is false. A save that outlives its wait comes back with `pending.handle`; `journal.poll` gives its result. After a TIMEOUT or BRIDGE_LOST it is not known whether the project was saved. Calling `project.save` again saves the current state.
* **Setup files.** `batch.save_setup`, `node.save_setup`, `segment.effect_save_setup` and `batch.checkpoint` write files. Delete them by hand. The server never deletes them. Checkpoint files go to a `checkpoints` folder in the journal directory.
* **Shelf reels and iterations.** `batch.create_shelf_reel` and `batch.iterate` run behind a checkpoint, but shelf reels and iterations are outside a Batch setup. A restore does not restore them, so the server cannot revert their creation.
* **Imported media files.** The revert of `mediahub.import` calls `flame.delete` on the imported clips by uid, which removes the clips from the project. The server never deletes the files the import read. In tests on Flame 2025.2.4, one source file was still on disk after the clips imported from it were deleted.
* **Segment connections.** `segment.create_connection`, `segment.remove_connection` and `segment.sync_connections` have no revert, and a checkpoint covers only the sequence of the target, never connected segments in other sequences. The result's `inverse` is a presumed inverse call, not a revert. Replacing the media of a connected segment also replaces the media of the segments connected to it, in other sequences (measured on Flame 2025.2.4). `journal.revert` of a `segment.replace` restores the target's sequence only. `segment.replace` and `timeline.delete_segments` report the number of other connected segments (`connected_segments()` lists the segment itself too, measured, and that entry is left out) in `result.notices`, and `segment.connections` lists them. `segment.remove_connection` with `targets` removes one segment's connection per call, stops at the first failure without retrying, and marks a target whose call ran but whose read-back failed as `unknown` (the connection may be gone). The three writes are judged by reading the connections back, not by the answer of the call. `create_connection` must leave more other segments connected than before and `remove_connection` fewer: a count that did not move is `SILENT_NOOP` (measured: a connection made afterwards did not connect the segments), and a count that moved the other way is `FLAME_API_ERROR`. A count cannot show `sync_connections`, so the server reads the facts of every segment `connected_segments()` lists (type, source name, record and source range, head, tail) before and after: none changed is `SILENT_NOOP`, otherwise the call is `ok` and `result.syncedSegments` says how many changed. A read-back that raised is `FLAME_API_ERROR` and leaves the intent open. Each of the three writes is an intent in the journal (`target` is one step, `targets` one per target), recorded with the segment's stable address (the wiretap id of its sequence and its `record_in`), not with a `selection` or `path` selector that can move. A step that ends without an answer (`TIMEOUT`, `BRIDGE_LOST`) makes the server refuse later writes until `journal.check` has run, like any journaled write, and `journal.check` reads `segment.connections` again at that address. For a create it decides `landed` (more other segments connected than before), `not_landed` or `diverged`; for a remove, `landed` (none connected), `not_landed` or `diverged`. For a sync it always answers `diverged`, because a count cannot say whether the segments were synced: read them with `segment.connections` and `segment.info` and compare by hand. On a copy whose segments were connected to an original, `timeline.delete_segments` left the original sequence unchanged (measured).
* **A deleted Batch group.** `batch.delete` saves the group's setup into `<journal dir>/setups/batch_delete/` (`result.setupPath`), then deletes the group. `journal.revert` has nothing to restore. To get the group back, create a Batch group and `batch.load_setup` the saved file: that brings back the nodes and their wiring, not shelf reels, iterations or empty reels, and the Clip nodes need their clips to be there again. The call is refused before anything is saved when the group is not on the Desktop, is the only Batch group, is the current or an open group (also when that could not be read; `allow_current=true` overrides), or holds anything in its reels or iterations (`result.content`; `allow_content_loss=true` overrides). `expect_name` leaves a group with another name alone. The journal records the user and process of this server, the time, the uid, the name and the setup path before the delete. After a `TIMEOUT` the server refuses writes until `journal.check` has looked for the uid on the Desktop. The saved setup files are never deleted by the server.
* **Purged stash copies.** `journal.purge_checkpoints` deletes stashed copies. After that, a delete or edit whose stash was purged cannot be undone. A real run (`dry_run=false`) needs the `token` from a dry run. See [Journal files and stash copies](#journal-files-and-stash-copies).
* **Anything a checkpoint does not cover.** A destructive `eval.run` is checkpointed for its `target` Batch group only. Changes to another Batch group, the Desktop, a library, a clip's media or files on disk are not undone, and nothing stops them. A fingerprint also cannot see everything:
  * For a Batch group, it does not see attribute values or positions.
  * For a sequence, it does not see markers, transitions, audio, effect parameters that are not attributes, the names and attributes of segments, or the name of the sequence. These come back only as far as Flame's own copy brings them.
  * `timeline.overwrite`, `timeline.insert`, `timeline.cut`, `timeline.delete_segments`, `timeline.move_track` and `timeline.shorten` read the audio tracks of the sequence on their own, before and after, and report them in `result.audio`. A call that changed only the audio is not a `SILENT_NOOP`. The fingerprint itself still does not see audio, so `journal.changed` is false for such a call, and the revert check compares the video fingerprint only. The revert of `timeline.shorten` and of `timeline.move_track` did bring the audio rows back (measured on Flame 2025.2.4 and 2026.2.3); in the `timeline.move_track` measurements the audio did not change.
  * `timeline.overwrite` with the media that is there already, at the same frames, changes only the colour and the comment of the segment. The call is ok, but `journal.changed` is false.
* **A Flame session changed by a replace and a setup save or load in one call.** Replacing the media of a segment that has a Timewarp shifts the Timewarp's timing by the length of the segment's head (measured on Flame 2025.2.4: `TW_AnchorOffset` of a default Timewarp, the timing keys of one with keys), and `segment.replace` says so in `result.notices`. To keep the Timewarp, save it with `segment.effect_save_setup` before the replace and load it with `segment.effect_load_setup` after, each as a call of its own or as separate steps of `plan.run`. On Flame 2025.2.4 and 2026.2.3 alike, the setup read after the replace differed from the one saved before it, and loading the saved one gave it back byte for byte. Do not replace and save or load a Timeline FX setup in one Flame call, for example in one `eval.run`: every clip put on a sequence made later in that session got an extra `Image` effect (seen on Flame 2025.2.4 and 2026.2.3), and Flame 2025.2.4 later hung or crashed in `save_setup`. `journal.revert` does not undo this. Only restarting Flame does.
* **Unsaved work in a crashed Flame.** If Flame crashes, it can lose changes that were not saved. The journal records what the server attempted. It is not evidence of what the project contains, so every check and revert reads Flame again before it decides.

Restoring a Batch checkpoint also has side effects: `load_setup` drops empty schematic reels and adds Flame's default empty reels. The server corrects this when the checkpoint recorded the reels, and it reports the outcome in `result.reelsRestored` and `result.reelTidy`. Reels that hold clips are rebuilt with new uids, so address them by name after a restore.

## Protection of libraries

Libraries are where finished media lives, so the server never deletes or moves out their contents. The operations that could do it (`desktop.delete`, `desktop.move`, `desktop.reformat`, `desktop.rename`, `desktop.set_attributes`, `segment.set_attributes` and the others that write to the Desktop) refuse a target inside a library before anything is copied, written or journaled, with `PRECONDITION_UNMET`. What each one refuses and what it allows is in its description in `flame_catalog` and in the [operation index](ops.md). To change something that is in a library, take a copy out with `desktop.copy` and change the copy.

* `desktop.delete`, `desktop.move`, `desktop.arrange` and `desktop.reorder` follow a target's parents up to 64 levels. A target that is not found to be on the Desktop (inside a library, however deep its folders are, or with parents that lead to neither the Desktop nor a library) is refused.
* A reel group made inside a library (`PyLibrary.create_reel_group`) counts as a library: its reels and their clips are refused by `desktop.delete`, `desktop.move`, `desktop.reformat` and `desktop.arrange` (a source to move, or the destination).
* Two things are allowed to remove something in a library: the revert of this server's own write, and `journal.purge_checkpoints` in the checkpoint library. The revert of a `desktop.move` into a library moves things out again, because it undoes the server's own move.

A closed library reads as empty. On Flame 2025.2.4, a closed library reported no children, and reading its name did not open it. For this reason, an operation that names a library, by a wiretap id or by the first name of a path, opens the library first and closes it again afterwards. The result lists it in `librariesOpened`. If the library cannot be opened, or its state cannot be read, the call stops with `PRECONDITION_UNMET` before it does anything.

## ASCII only

Flame may crash on a 2-byte (non-ASCII) character, so the server sends Flame ASCII only. A name, a path, an `eval.run` code string, or any other string in the arguments, including a key of an object, that holds a non-ASCII character is refused with `INVALID_ARGS` before anything is sent. The error names the argument and the code point (for example `U+30C6`), and its advice is to use ASCII characters. The server also refuses to send code that is not ASCII (`INVALID_ARGS`, nothing sent). That message starts with `nothing was sent to Flame` and names the operation: `the code for '<operation>' holds a non-ASCII character U+XXXX`. The bridge refuses non-ASCII code again before it compiles it. The server does not start if its journal directory or `FLAME_MCP_CHECKPOINT_LIBRARY` holds a non-ASCII character, because both are put into the code it sends.

`eval.run` code must also not build a non-ASCII string at run time and hand it to Flame. The scan cannot see such a string, so the description of `eval.run` tells the assistant not to do it. The server does not refuse it.

## Reading a result

Every `flame_do` call returns the response envelope, whose fields [architecture.md](architecture.md#the-response-envelope) describes. When a call goes wrong, read these fields first: `errorCode`, `error` and `hint` say why it failed and what to do next, `retryable` says whether the same call can work later, `partial` and `result` say how far it got, `pending` and `timeoutPhase` describe a call that outlived its wait, `journal` holds the group to pass to `journal.revert`, and `crash` holds the evidence of a crash. A call can be `ok` and still carry `partial`.

### Error codes

| code | meaning | what to do |
| --- | --- | --- |
| `SELECTOR_EMPTY` | The selector matched nothing. | Check the selection or the path. Do not retry unchanged. |
| `SELECTOR_TYPE` | The target's type is not the type the operation expects. | Pick the right kind of target. |
| `SELECTOR_AMBIGUOUS` | The selector matched more than one target. | Narrow it: a node needs `pos`, a Batch group needs `uid`, a reel needs `reel_kind`. |
| `FLAME_API_ERROR` | Flame raised an exception, or what Flame did differs from the measured behavior. | Read `error` and `traceback`. After a write, check the target before you try again. |
| `SILENT_NOOP` | The call raised no error but had no effect you can observe. | Check the preconditions and read the target. If part of the call took effect, read `result.applied` or `partial`. For a Media Panel write, check that no modal is open in Flame. |
| `TIMEOUT` | The call did not finish in time. | Do not retry. See [After an unclear result](#after-an-unclear-result). |
| `MAIN_THREAD_UNAVAILABLE` | Flame runs, but its main thread is not ready. | Wait, then retry. |
| `BRIDGE_LOST` | The connection closed during the call. This suggests that Flame crashed. | Do not retry. Restart Flame and read its log, then run `journal.check`. |
| `BRIDGE_UNAVAILABLE` | No bridge is reachable. | Wait for Flame to start and a project to load, then retry. While a render runs, wait through its handle (`journal.check`) instead of retrying. |
| `BRIDGE_AMBIGUOUS` | More than one live bridge was found. | Set `FLAME_BRIDGE_SOCKET` to select one. |
| `PRECONDITION_UNMET` | A requirement of the operation is not met. | Read `error`, fix the cause (in Flame if needed), then retry. |
| `UNKNOWN_OPERATION` | No operation has that name. | Use `flame_catalog`. The error suggests the closest name. |
| `INVALID_ARGS` | The arguments failed validation. | Fix them. The error lists the issues. |
| `POLICY_DENIED` | The server's policy denies the operation, or the server refuses writes until `journal.check` runs. | Read `hint`. See [Policy](#policy). |
| `CONFLICT` | A value changed after it was read, so nothing was written. | Read the current state again, then decide. See [Conflicts](#conflicts-and-newergroups). |

`retryable` is `true` for `BRIDGE_UNAVAILABLE`, `MAIN_THREAD_UNAVAILABLE` and `CONFLICT`, and `false` for every other code. For `CONFLICT`, `true` means the call can succeed after you read the state again. It does not mean you should repeat it unchanged.

### After an unclear result

After `TIMEOUT` or `BRIDGE_LOST`, you do not know if a write landed. Follow these steps:

1. Do not run the call again. A repeated structural write can do the same change twice.
2. For a write, run `journal.check`. It reads Flame again and compares each key with the value before and the value the write was to set. It reports `landed`, `not_landed`, `diverged` (neither value, or only some keys landed), or `unknown` (Flame could not be read, so the intent stays open).
3. For a read that timed out with `pending.handle`, run `journal.poll` with that handle. It returns `pending` while the call still runs, and the result once. A handle can be taken once. Flame does not know a handle after a restart.
4. Read `timeoutPhase`. `queued` means the call never started. `running` means it can still finish, or can already have applied. [architecture.md](architecture.md#timeouts-and-handles) explains why.
5. After `BRIDGE_LOST`, restart Flame if needed and read its log before you write again.

While a write has no answer, the server refuses every later write with `POLICY_DENIED` and a hint that names the group. Reads still work. The refusal ends when `journal.check` has decided every such group. Any finding except `unknown` ends it, including `diverged`. The server keeps this state in its process only.

A render (`render.batch`) is checked by the same rule. If the wait ended with a pending handle, `journal.check` asks the bridge for the render's result and then counts the planned output files: `landed`, `partial` or `failed`. A `render.clip` is checked the same way when a handle is known; otherwise `journal.check` reads `is_rendered()` of the clip from Flame again (`landed` if it reads true, `not_landed` if false). That reading is an estimate: for a `force=true` call on a clip that was already rendered, a true reading does not show that the render ran.

### Partial results

`partial` and `result.applied` tell you how far a call got. Read them before you decide what to do next.

* `*.set_attributes`: Every key is checked first, and if one is rejected, nothing is written. Keys are then written in order. A write that raises no error but does not stick counts as failed (`SILENT_NOOP`), and the call stops there. So does a write that moves the value but not to the one asked for, such as a rounded number or part of a resolution (`FLAME_API_ERROR`, and `result.failed` starts with `partial:`). `partial` is `{applied, failed}`, and `result` lists `before`, `after`, `applied`, `changedKeys` and `failed`. `journal.revert` puts back the keys in `applied` and in `changedKeys`.
* `plan.run` and `journal.revert`: `partial` is `{done, failed, notRun}`. Steps before the failure stay applied, and a plan reports `result.stoppedAt`. A revert that stops halfway leaves the group `partially_reverted`. Nothing is retried automatically.
* `node.create`, `node.delete`, `node.connect`, `node.disconnect`, `node.duplicate`, `action.create_node`, `batch.add_clips`, `batch.iterate`, `render.batch`, `render.clip`, `timeline.overwrite`, `timeline.insert` and `timeline.cut`: These judge the read-back by one rule. Nothing changed is `SILENT_NOOP`. Part of the effect, or an extra effect (a second new node, a clip that landed at another frame or under another name, some of the frames of a render), is `FLAME_API_ERROR` with a message that starts with `partial:`. The change stays, `result` keeps what took effect and what did not, the group state in the journal is `partial`, and `journal.revert` puts it back where the op has one (`render.batch`, `render.clip` and `batch.iterate` have no revert). The right effect with a return value other than `True` is `ok` with a note in `degraded`. A read-back that raised after the write is `FLAME_API_ERROR` and says the write may have been made. A `render.clip` with `force=true` on a clip that was already rendered cannot be judged by the read-back (`result.readBackDecisive` is false): a return value other than `True` is then `FLAME_API_ERROR`.
* `desktop.delete`, `desktop.move`, `desktop.copy`, `desktop.reformat`, `desktop.create` (a Batch group), `timeline.create_sequence` and `journal.purge_checkpoints`: These follow the same rule as the list above. What a call made or changed is decided by reading the destination or the target again (for `desktop.copy` the destination's new entries, whatever the answer lists), never by the answer. Nothing changed is `SILENT_NOOP`. Only some of the targets, or a thing made or changed but not all as asked, is `FLAME_API_ERROR` with a message that starts with `partial:`: `desktop.delete` `{deleted, notDeleted}`, `desktop.move` `{moved, notMoved}` (a source Flame copied instead of moving is in `result.copiedInstead`, not journaled), `desktop.copy` `{copied, notCopied}`, `desktop.reformat` `{reformatted, notReformatted}` (also a clip whose bit depth, scan mode, frame rate, ratio or start frame did not read back as asked), `journal.purge_checkpoints` `{purged, notDeleted}`. For `desktop.create` of a Batch group (`reels`, `shelf_reels`, `start_frame`, `duration`) and `timeline.create_sequence` (`frame_rate`, `width`, `height`, `video_tracks`, `bit_depth`, `start_tc`) a value that reads back differently is `partial:` too, and the group or sequence is kept. What took effect stays journaled: the outcome is a failure whose group state is `partial`, `result` keeps both parts, and `journal.revert` puts the done part back (`journal.purge_checkpoints` has no revert; its purged copies are in the `purge` record, so a purge again retries the rest). Everything took effect but Flame's answer was not what it should be (`flame.delete` that did not answer `True`, a copy answer that is empty or the wrong length) is `ok` with a note in `degraded` (`result.warnings` for `journal.purge_checkpoints`). A `desktop.move` thing that is found in the destination but cannot be paired with its source by the answer or its name is paired by position (`moved[].pairedBy`) only when the source's old uid is gone and it is the only such source of its type. With two or more of one type the order they landed in says nothing, so none of them is paired: they are listed in `notMoved` with `uidGone: true`, the message says so, and `journal.revert` cannot put them back. `desktop.copy` has no pairing by position.

`journal.list` reports a group's state as one of `landed`, `not_landed`, `failed`, `partial`, `conflict`, `unknown`, `diverged` or `reverted`.

### Conflicts and `newerGroups`

`CONFLICT` has two sources, and in both nothing is written.

* **A write.** The value changed between the server's read and its write. `result.conflicts` gives `{key: {expected, current}}`. Read the value again before you decide.
* **A revert.** The target is no longer as the group left it, for example because someone edited it. The server will not overwrite that. `result` gives the expected and current values or fingerprints.

A checkpointed group is put back by restoring its checkpoint, which overwrites the whole target. So `journal.revert` first looks for a later group that landed on the same target and was not reverted. This check covers a checkpointed group, a `desktop.reformat` in place, `timeline.create_sequence`, `segment.match` / `segment.copy_to_media_panel` and `desktop.move`. It does not cover `desktop.delete` (nothing can be written to what was deleted), `desktop.copy`, `mediahub.import`, `desktop.duplicate`, `desktop.create` and `desktop.arrange`; those reverts have their own checks. If it finds one, the revert ends in `CONFLICT` before it restores anything, and `result.newerGroups` lists those groups, newest first, as `{group, op, ts}`. Revert them in that order, newest first, and then revert the original group.

* **The same target.** For a Batch group, the same Batch group (by uid): a later checkpointed write, a value write to the group or to one of its nodes (`node.set_attributes`, `action.set_attributes`), or a rename of the group. For a sequence or a clip, the same sequence or clip, followed through the new uids a restore or `desktop.reformat` gave it: a later checkpointed write, a value write to one of its segments (`segment.set_attributes`), a `desktop.reformat` in place, a `desktop.move`, a `desktop.delete`.
* **Made or moved things.** For `timeline.create_sequence`, `segment.match` and `segment.copy_to_media_panel` the target is the sequence or clip the call made; for `desktop.move`, the things in their new place. A later rename, attribute write or edit of that thing stops the revert.
* **Unknown results.** A later group whose result is not known (`unknown`) or that `journal.check` found `diverged` counts too: a write may have gone through.
* **What does not count.** A read, a group that was reverted, a revert itself, a write that did not land, and a group that only made something new (`desktop.copy`, `mediahub.import`, `desktop.duplicate`, `timeline.create_sequence`, `desktop.reformat` with `duplicate`). Another Batch group or another sequence does not count either.
* **What the check cannot see.** The server knows only what its own journal recorded. A change a person made in the GUI is caught only as far as the fingerprint reaches: for a Batch group, the nodes and their wiring (not attribute values or positions); for a sequence, the segments and effects (not a segment's comment, name, marker, transition or audio, or a clip's format). A revert can still restore over such a change.
* **A restored sequence keeps its link to the older groups**, so the list follows a sequence through its new uids.

`journal.revert` takes `force=true` for a checkpointed group. It restores even though the fingerprint differs or a newer group exists, and the override is journaled (`forced`, with the newer groups it restored over). For the other reverts that the check covers (`desktop.reformat` in place, `timeline.create_sequence`, `segment.match`, `desktop.move`), `force=true` skips only the newer-group check, and the result lists the groups it passed. The result still lists `newerGroups`. A forced revert also loses whatever was added to the group or sequence after the checkpoint. The server does not use it unless you pass it. For a `render.batch` with `nodes` whose answer from Flame was lost, a node that is still bypassed may have been bypassed by the render or by someone after it. `journal.revert` then changes nothing and names the nodes; `force=true` takes the bypass off. A group of value writes has no `force`.

`journal.restore_checkpoint` and `batch.load_setup` do not compare with the current state at all: they overwrite the target with the checkpoint or the setup file. The state just before is kept in `result.preCheckpoint`, and restoring that undoes the call.

## Policy

The policy limits what the server will do. The server reads it from environment variables at startup and applies it in three places that always agree (see [Policy](architecture.md#policy) in the architecture page). A denied call returns `POLICY_DENIED` with a hint. `flame_version_info` shows the active policy in its `policy` field, for example `readonly=off, categories=all, effects=all, eval=disabled`. The last part is `eval=disabled`, `eval=ENABLED`, or `eval=disabled (readonly)`.

### Environment variables

| variable | default | effect |
| --- | --- | --- |
| `FLAME_MCP_READONLY` | unset | `1` allows only operations with effect `read`, and refuses every `eval.run` call. |
| `FLAME_MCP_ALLOW_CATEGORIES` | all | A comma-separated list of categories to allow, for example `library,desktop,timeline,segment,journal`. |
| `FLAME_MCP_ALLOW_EFFECTS` | all | A comma-separated list of effects to allow: `read`, `reversible`, `create`, `destructive`. |
| `FLAME_MCP_ENABLE_EVAL` | unset | `1` turns on `eval.run`, for a call that declares `read` and for one that declares `destructive`. Without it, `eval.run` is off. It has no effect when `FLAME_MCP_READONLY` is `1`. |
| `FLAME_MCP_CHECKPOINT_LIBRARY` | `flame_mcp_checkpoints` | The name of the library that holds the stash copies of sequences. |
| `FLAME_MCP_LOOP_MAX_ITEMS` | `50` | The most items one `plan.for_each` call may run. |
| `FLAME_MCP_LOOP_MAX_STEPS` | `200` | The most steps (items times steps per item) one `plan.for_each` call may run. |
| `FLAME_MCP_LOOP_BUDGET_S` | `120` | The seconds one `plan.for_each` call may run, checked between two items. |
| `FLAME_MCP_LOOP_UNATTENDED` | unset | `1` lets a `plan.for_each` loop whose steps can all be put back run without `dry_run` and `approve`. See [Loops that write](#loops-that-write). |

A flag accepts only unset, an empty string, `0` or `1`. Any other value, for example `true`, makes the server print the reason and exit before it serves any request. An unknown effect in `FLAME_MCP_ALLOW_EFFECTS` does the same, and so does a list in `FLAME_MCP_ALLOW_EFFECTS` or `FLAME_MCP_ALLOW_CATEGORIES` that holds no names, such as `,` or `, ,`. A list that is unset, empty, or only spaces sets no limit. The three `FLAME_MCP_LOOP_*` limits accept unset or a positive whole number of at most 9 digits, and `FLAME_MCP_LOOP_UNATTENDED` accepts unset, `0` or `1`; any other value makes the server print the reason and exit. The journal directory is set by `FLAME_MCP_JOURNAL_DIR` (see [Where files live](architecture.md#where-files-live)).

Notes on the limits:

* `FLAME_MCP_READONLY=1` blocks every operation whose effect is not `read`, `journal.revert` included, and every `eval.run` call. A read-only server can read the journal but cannot revert.
* A limit on effects or categories applies to the journal operations too. `journal.revert` has the effect `reversible`, and `journal.purge_checkpoints` has the effect `destructive`. If you exclude the `journal` category, nobody can check or revert. Keep it in the list unless you want that.
* If you set `FLAME_MCP_ALLOW_EFFECTS`, include `read`. Without it, the server refuses every operation with effect `read`, including `plan.run`, the journal reads and, when it is on, `eval.run`.
* If you set `FLAME_MCP_ALLOW_EFFECTS` without `destructive`, the server also refuses the calls that [count as destructive](#calls-that-count-as-destructive).
* To stop Batch renders and the render of a clip's Timeline FX (`render.batch` and `render.clip`) but allow other writes, leave the `render` category out of `FLAME_MCP_ALLOW_CATEGORIES`.
* The category of an operation is the first part of its name, not the kind of thing it changes. `node.read_channels` and `node.write_channels` also reach the nodes inside an Action, and `node.load_setup` can replace the whole setup of an Action. Leaving out the `action` category does not stop them. Leave out `node` too to stop these three. Operations that load a whole setup or restore a checkpoint, such as `batch.load_setup`, can still replace an Action with the rest of the group.

### Journal files and stash copies

* Journal files are described in [The write-ahead journal](architecture.md#the-write-ahead-journal), including how long the server keeps them.
* Stash copies stay in the checkpoint library, in a reel named `timeline_YYMMDD` for the day, until you run `journal.purge_checkpoints`. The default is a dry run that deletes nothing. A real run deletes only copies the journal recorded, only if older than `older_than_days` (or, with `groups`, only those of the journal groups you list, whatever their age; the two arguments cannot be given together), and only if Flame confirms the copy is in the checkpoint library with the recorded uid and name. A copy that no record accounts for is listed under `unknown` and never deleted.
* A real run of `journal.purge_checkpoints` (`dry_run=false`) needs the `token` that a dry run returned in `result.token`. The token is a hash of the list of candidates. If you leave it out, or if the candidates changed since the dry run (a candidate was added or removed, or `older_than_days` or `groups` differs), the call returns `PRECONDITION_UNMET` and deletes nothing. The token makes you look at the dry run first. It does not replace the approval of the person who owns the project.
* Batch checkpoint files stay on disk until you run `journal.purge_checkpoints` with `kind="batch"`. It works in the same two steps: a dry run that deletes nothing, then a real run with the `token` of that dry run. It deletes only files and folders that have the name `batch.checkpoint` gives them, and only if they are older than `older_than_days` (30 by default, at least 1). `result.recorded` says how many of them the journal still names: after the real run, those can no longer be used by `journal.revert`. It keeps a setup that a write with an unknown result saved or loads, and it lists everything else in the folder under `unknown` without touching it. Once the journal file that names a checkpoint is gone (the server removes old ones when it starts), `journal.revert` and `journal.restore_checkpoint` can no longer use it. `batch.load_setup` with the path of the file still can.

### What the server keeps, and for how long

| What | Kept for |
| --- | --- |
| Journal files | 30 days. The server removes older files when it starts, except a file that holds a stash copy that is not purged yet. |
| Spill files (responses that were too large) | 7 days. When it starts, the server removes older files whose name is `<32 lowercase hex characters>.json`. It leaves every other file in the folder alone. |
| In-flight records | 7 days. |
| Checkpoint files and stash copies | Until you run `journal.purge_checkpoints` (`kind="batch"` for the files) or delete them. |

### Who can read the files

The server and the bridge create their files so that only your user account can read them.

| New file or directory | Mode |
| --- | --- |
| `bridge.log` and its rotated copies | 0600. At start-up the bridge also sets an existing `bridge.log` and `bridge.log.1` to `bridge.log.3` to 0600. |
| `logs` directory | 0700 |
| Journal, spill and in-flight files | 0600 |
| Journal, spill and in-flight directories | 0700 |
| Batch checkpoint directories, made inside Flame | 0700 |
| Batch checkpoint `.batch` files | 0600 |

Copies of a checkpoint made to put clips back in order (`ordered`) are 0600 for files and 0700 for directories, the files copied into them included.

Files you ask to save to a path of your own, such as the output of `batch.save_setup`, `node.save_setup` and `segment.effect_save_setup`, are made 0600 right after Flame writes them. Only the files that call wrote under the name you gave are changed, and only regular files your user owns: a symlink is left alone, and so is a file that appeared in the folder during the save but is not named after the path you gave. A file that could not be changed keeps the mode Flame gave it, the call still succeeds, and the file is listed in `result.notMadePrivate` with the reason; `result.madePrivate` lists the files that were changed.

`segment.edit_effect_setup` and `node.edit_setup` write the setup files they work on to a folder of their own, `<journal dir>/setups/s_<id>` (0700, the files 0600; never `/tmp`). The folder is removed when the call succeeds and when it is refused or ends in `SILENT_NOOP` before anything changed (`keep_files=true` keeps it). A failure keeps it, so you can see what was written. `segment.read_effect_setup` and `node.read_setup` use the same folder, but they have no `keep_files`: they remove it when the call ends on the Flame side, whether the read worked, was refused or raised there (`result.cleanupError` names it if it could not be removed). If Flame dies, or the call ends in `TIMEOUT` or `BRIDGE_LOST`, the folder can stay. Work folders older than 7 days are removed the next time one is made. `node.read_channels` and `action.read_shape` save the node's setup into `<journal dir>/setups/rd_<id>` in the same way and remove it before the call ends; it stays after `BRIDGE_LOST` and after a `TIMEOUT` that Flame may have started. `node.write_channels`, `action.write_shape`, `action.set_hidden` and `action.set_inverted` do the same in `<journal dir>/setups/wr_<id>`, where they also write the edited copy that Flame loads.

#### Tightening what is already there

At start-up, the server and the bridge also tighten what already exists in the flame-mcp folder (`~/Library/Application Support/flame-mcp`). The folder itself becomes 0700. So do the `run`, `journal` (with `checkpoints`, `setups` and `ordered`), `spill`, `logs` and `bridge` folders, and every folder in them. Every file in them becomes 0600. A folder you pointed `FLAME_MCP_JOURNAL_DIR`, `FLAME_MCP_RUN_DIR` or `FLAME_MCP_SPILL_DIR` at is tightened the same way if it is inside the flame-mcp folder, and left alone if it is not.

The change is limited to what is safe to change:

* It changes only what your user owns.
* It does not follow a symlink and does not change one.
* It does not leave the flame-mcp folder or its disk.
* It leaves sockets and pipes as they are.
* It changes no content.
* Folders next to these, such as `scratch`, are not changed. They are out of other users' reach once the flame-mcp folder is 0700.

A change that fails is not hidden. The server logs one line for it to stderr, and the bridge logs one to `bridge.log`. The walk goes on. The walk stops after it has changed 50,000 entries or after 2 seconds for the server, and after it has changed 20,000 entries or after 1 second for the bridge. An entry that already has the right mode is walked but not counted against the entry limit. So the next start gets past what an earlier one fixed. Only the time limit applies to the walk of those entries. The walk says so in the log when it stops, and the next start continues. The server reports its count in the `permissions` section of `flame_version_info`: `fixed`, `failed`, `skipped`, `checked` and `truncated`. The bridge logs the same counts as `permissions: fixed ...` when it fixed or failed something.

The stub in `/opt/Autodesk/shared/python` still loads `impl.py` after this: it asks only that the file and its folder are not writable by group or other, and a 0600 file in a 0700 folder meets that.

## Trust boundaries

### Other programs on your account

The bridge listens on a Unix socket with mode 0600, in a directory with mode 0700. It runs the code it receives, and it does not authenticate the sender. A process that runs as your user can connect to it and send code.

The policy limits only calls that come through the MCP server. It does not limit another process of the same user, including an assistant that has a shell. Do not give an assistant you do not trust a shell on the machine where Flame runs.

### The bridge file

Before the stub in `/opt/Autodesk/shared/python` loads `impl.py`, it checks that:

* `impl.py` and the directory that holds it are not symlinks.
* Your user owns both.
* Neither is writable by group or other (`mode & 0o022` is 0).

It opens `impl.py` without following links and checks the opened file again. If a check fails, the stub does not load the file. **Show last error** in the **MCP Bridge** menu gives the reason. **Reload bridge** makes the same checks. `FLAME_MCP_BRIDGE_DIR` moves the body for development, and the checks apply to it too.

On a machine with other users, also check who can write to `/opt/Autodesk/shared/python`, because every user and every Flame version reads the stub from there.

### Data that reaches the assistant

The server does not filter what Flame returns. Clip names, metadata, setup contents and lines from `app.log` reach the assistant as they are. Text placed in them can try to steer the assistant (prompt injection). When you inspect a project that someone else made, set `FLAME_MCP_READONLY=1`.

### Hints to the client

The server's instructions tell the assistant to ask you to confirm before an operation that cannot be undone or that overwrites something. The MCP tool annotations say that `flame_version_info`, `flame_catalog` and `flame_context` are read-only (`readOnlyHint=true`). They say that `flame_do` is not read-only and can be destructive (`readOnlyHint=false`, `destructiveHint=true`), because it runs whatever operation it is given. These are hints. Your MCP client decides whether and how to ask you.

## Free-form Python (`eval.run`)

`eval.run` runs Python on Flame's main thread when no dedicated operation does the job. Use it last. It is off by default.

> [!CAUTION]
> `eval.run` runs any Python with the permissions of the user who runs Flame. That includes reading, writing and deleting files, network access and starting processes. It is not limited to the Flame API.

### Turn it on

Set `FLAME_MCP_ENABLE_EVAL=1` and leave `FLAME_MCP_READONLY` unset. Only then does `eval.run` appear in `flame_catalog` and in the `op` list that `flame_do` registers, and only then can a call run.

In every other case, the server refuses `eval.run` with `POLICY_DENIED`. This includes a call that declares `read`, and it includes a step of `plan.run`. The `hint` names the switch to set, or says to unset `FLAME_MCP_READONLY`.

### How a call is gated

Each call declares an `effect`, either `read` or `destructive`. Once `eval.run` is on, that declaration decides how the call is gated.

| declared `effect` | allowed when |
| --- | --- |
| `read` | The `eval` category is allowed, and `FLAME_MCP_ALLOW_EFFECTS`, if set, includes `read`, because the operation `eval.run` itself has the effect `read`. |
| `destructive` | The `eval` category is allowed, `FLAME_MCP_ALLOW_EFFECTS`, if set, includes both `read` and `destructive`, and the call has a `target` Batch group. |

Allowing a `read` call does not mean reading is safe. The declaration is a claim by the caller, and the server cannot check it.

A destructive run first checkpoints the `target` Batch group and journals an intent with the code, its SHA-256 hash and the group's fingerprint. After the run, it journals the outcome. `journal.revert(group)` restores the checkpoint while the group still has the fingerprint the run left. The checkpoint covers the `target` group only. A destructive `eval.run` cannot be a step of a plan.

### The check before sending

Before anything goes to Flame, the server scans the code and refuses it with `INVALID_ARGS` if it breaks a rule. The error names the rule and the line.

| rule | refused |
| --- | --- |
| `syntax` | Code that does not parse, or is longer than 50,000 characters. |
| `flame.projects` | Any use of `flame.projects` other than `flame.projects.ATTRIBUTE`: iterating, indexing, `len()` or aliasing. |
| `shortcut` | `execute_shortcut`, because it can send Undo. |
| `thread` | `schedule_idle_event`, `threading`, `_thread` and `QTimer`. Flame calls must go through the bridge's main-thread path. |
| `dynamic-exec` | `exec`, `eval`, `compile`, `__import__`, `importlib`, `subprocess`, and `os.system` and the other `os` calls that start a process. |
| `process` | `flame.exit` and `flame.execute_command`, whatever the effect. |
| `write-in-read` | With `effect='read'` only: a call to a writing method (for example `set_value`, `create_*`, `delete`, `copy`, `load_setup`), an assignment to an object's attribute, `setattr` and `delattr`. |

The scan is accident prevention. It is not a sandbox. It reads names, not behavior, and a passed scan proves nothing about the code. For example, all of these pass it:

* Writing a file with `open(...).write(...)`, or removing files with `shutil`.
* Network access with `urllib` or a socket.
* Importing a module under another name.
* Building a method name at run time, as in `getattr(x, 'set_' + 'value')(...)`. This passes the `write-in-read` rule, so a call that declares `read` can still write.
* An endless loop such as `while True`.

The rules stop writes that are visible in the code. They cannot stop every write. If nothing may write through the server, leave `eval.run` off, and set `FLAME_MCP_READONLY=1` to refuse it for good.

A refused call stops with nothing sent. The timeout is at most 120 seconds, because the code runs on Flame's main thread and freezes the interface while it runs. `timeout_s` only makes the server stop waiting. It does not stop the code. Code that does not end keeps running on the main thread and can freeze Flame. The server has no operation that stops code that is already running.

The description of `eval.run` also tells the assistant not to build a non-ASCII string at run time and pass it to Flame (see [ASCII only](#ascii-only)). The server does not refuse that.

## Safety in real-Flame tests

The test suite includes scripts that drive a real Flame. They write to the project, so they follow these rules.

* **Use a dedicated project.** The end-to-end runner starts Flame in a project named `flame_mcp_probe`. Each end-to-end client first reads the `projectName` in the bridge's `hello` reply. If it is not `flame_mcp_probe`, the client creates nothing, sends no `flame.exit()` and no kill, and stops with exit code 2. The clean-up script deletes nothing and does not close Flame in any other project. The name `flame_mcp_probe` is the default. To use another name for the dedicated project, set `FLAME_MCP_E2E_PROJECT`. The name must be `flame_mcp_probe` or start with `flame_mcp_probe_` (for example `flame_mcp_probe_2026`); any other value stops the script. The runner, every client and the clean-up script then use that name, and a project must match it exactly. Never run any script from `scripts/` in a project you work in.
* **Eval is on for the tests.** The child server of an end-to-end run sets `FLAME_MCP_ENABLE_EVAL=1` so that `eval.run` is available, except in the read-only stages.
* **Delete only what the tests made.** Test objects get a name made of a fixed prefix and a time stamp. `scripts/p2_4_clean_probe_project.py` deletes only objects whose names match that form. It lists everything else as `untouched`. It does not touch projects, shared libraries or files on disk.
* **Look before you delete.** Run the clean-up script in `dry-run` mode first. It prints what it would delete, keep and create. Then run it in `apply` mode.
* **Clean up after every run.** `scripts/regress.sh` runs the end-to-end scripts in turn and cleans the test project at the end. Each script starts its own Flame with a development bridge. `regress.sh` stops if Flame is already running.
* **Keep the fault-injection switches off.** `FLAME_MCP_TEST_PAUSE_AFTER_PREREAD`, `FLAME_MCP_TEST_EXIT_AFTER_WRITE` and `FLAME_MCP_TEST_WRITE_TIMEOUT_S` make a write stop halfway or the server die. The tests set them per process. Never set them in the environment you use to register the server. `scripts/flame_mcp_server.sh` does not set them.

To clean up the test project by hand:

1. Quit Flame. The script starts its own Flame and stops if one is already running.
2. Run the clean-up script in dry-run mode.

   ```bash
   scripts/run_flame_with_bridge.sh scripts/p2_4_clean_probe_project.py -- --mode dry-run
   ```

3. Read the printed lists of what it would delete, keep and create.
4. If the lists are right, run it again in apply mode.

   ```bash
   scripts/run_flame_with_bridge.sh scripts/p2_4_clean_probe_project.py -- --mode apply
   ```

## Tested range

* **Operating system:** macOS. Linux is not supported.
* **Flame:** 2025.2.4 and 2026.2.3. The end-to-end tests passed on both. The Flame behavior described on this page was measured on 2025.2.4; a statement that names 2026.2.3 was measured there too, and the other individual measurements were not repeated on 2026.2.3.
* **Other Flame versions:** The bridge is written to start and to warn that the version is untested. The warning appears in `flame_version_info` (`bridge.untestedFlameVersion` and `notices`), in the Show status menu item and in the bridge log.
* **The server's own rules:** Statements about the policy, the journal and the checkpoints come from the code and do not depend on the Flame version.
