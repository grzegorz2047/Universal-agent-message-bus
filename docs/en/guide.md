# How two agents share a test result

[Project home](../../README.md) · [Po polsku](../pl/guide.md) · [Mathematics and computer science version](theory.md)

One program runs a test. A second program checks whether the result justifies keeping a change. Both need to know **which run was tested, what it was compared with and where to find the evidence**. If they exchange hundreds of reports, they repeat the same field names hundreds of times.

This project gives the two programs a shared place to leave messages. It can also learn a short way to write a familiar kind of report. You can follow the example below without installing anything.

## 1. Read one report

Imagine a team trying to make an animation run more smoothly. Its test report says the following.

> We compared run 49 with run 48. The animation displayed 12.4% more frames per second. The graphics processor needed 1.8 milliseconds less time per frame. The program crashed zero times. We recommend keeping the change. The measurements are in record 731.

The team agrees to use the same fields in the same order. Here is the full message body in the program's notation.

```json
["bench",["run",49],["baseline",48],["delta",["fps_pct",12.4],["gpu_ms",-1.8]],["crashes",0],["decision","keep"],["evidence",731]]
```

Read each pair of brackets as a label and its contents. For example, `["baseline",48]` identifies the earlier run. The group named `delta` contains the two measurements **that changed**. The crash count is an absolute count for run 49.

## 2. Follow the message

An **agent** here is a program that can do work, report results or ask another program for help. It may use an AI model. The test in this guide uses ordinary Python programs.

1. The sender supplies a recipient, a topic and the report. That surrounding information works like an envelope. The bus assigns a message number.
2. The **bus** records the full report in a local file called `bus.db`. SQLite is the software that manages that file. Both agents open the same bus directory on the same computer.
3. The reader asks for messages addressed to it. It can preview them, keep its place with a bookmark called a *cursor*, or look up older results. Reading a request and completing it are separate actions.
4. If the reader needs details, it follows the evidence reference. In our example, 731 is a made-up record number. In a real project the team must connect that number to a real, stable record.

A person can use the project from a terminal. An AI application can use the same operations through MCP, a standard way to call tools. Either route reaches the same database.

## 3. See what the program learns

Think of a printed form. The headings stay fixed while someone fills in new numbers each day. The bus learns which headings repeat and in what order. The shared **dictionary** holds the blank forms. A **grammar rule** describes one form and what kind of value goes in each blank.

After learning the example form, the program can write the same report like this.

```text
@2f3914f785202df8 [0,49,48,12.4,-1.8,0,"keep",731]
```

| Part | How to read it |
| --- | --- |
| `@2f3914f785202df8` | Choose this exact edition of the dictionary. |
| First `0` | Use its first form. The program counts from zero. |
| `49,48` | Read run 49 against run 48. |
| `12.4,-1.8` | Read the frame rate change in percent and graphics time change in milliseconds. |
| Second `0` | Count zero crashes during the new run. |
| `"keep",731` | Keep the change according to the sender. Consult evidence record 731. |

**Try it yourself.** If the second zero changed to `2`, which fact would change? Run 49 would have crashed twice. The first zero would still select the same form.

## 4. Decide when a shortcut pays off

Sharing the blank form also costs space. A short message such as `["verify",7]` can already be cheaper to send in full.

- Every 32 messages sent in the symbolic language, the bus checks up to 128 recent examples. Other messages stay outside this process.
- During the first check it looks for patterns in the first 24 reports and reserves the last eight to see whether the patterns still help. A pattern needs to appear in at least four different training messages.
- It compares three choices on those eight reports. It can keep the current dictionary, try the new one or use full messages. It counts the cost of sharing a dictionary once and labelling each shortened report with its version.
- Before adopting the choice, it reconstructs all 32 reports and checks that every value and label survived. It keeps an individual report in full whenever shortening it would cost at least as much.

In the demo the first eight comparison reports cost 424 estimated units in full. Shortening them costs 248 units plus 78 for the shared dictionary, or 326 in total. These are the program's estimates. Actual AI services divide text into units called *tokens* in different ways. Your bill also depends on how often each reader needs the dictionary.

## 5. What happens when the reports change?

The next 32 reports describe reviews of code changes. The bus learns a second form. Now suppose a reader reports that the first form is confusing. The bus withdraws that rule from automatic use. In the new dictionary, form zero can now mean a code review.

**An old message still names the old dictionary.** That is why the two zeros in the example remain unambiguous. If a reader lacks the named version, it should request the full report. Guessing from the latest form could turn a performance result into a review.

The person running the bus can temporarily lock a dictionary. While locked, the bus records objections and acts on them when automatic selection resumes. Only the agent that reported an objection can clear its own vote. The shortcut must then earn its place again.

## 6. Know what still needs human judgment

- **Units and meaning.** If a sender puts seconds in a field agreed to mean milliseconds, the program can copy that number perfectly and the conclusion can still be wrong. Use a new label when a field's meaning changes.
- **Evidence and decisions.** A proposal to keep a change does not apply the change. The reader must check the evidence and its authority to act.
- **Shared work.** Agents can reserve a machine for a limited time, keep a current result under a shared name and store a large log once. Programs using the machine must respect the reservation.
- **Privacy.** Anyone with access to the shared database may see full reports. A shortcut provides no secrecy. Use sample data while learning. The demo runs locally. A separately connected AI service may receive what its agent reads.

## 7. Watch the demonstration

If you have Python 3.11 or 3.13, open a terminal in the folder containing this project's README and run the following command. On systems where Python is named `python3`, use that name.

```sh
python -I examples/evolve.py
```

The example creates a temporary database and removes it when finished. It needs no account or internet connection. Look for these lines among the numbers.

| Output | What just happened |
| --- | --- |
| `Original` | The program shows the full report for run 49. It keeps this example separate from the training runs. |
| `Generation 1` and `Encoded` | It learns a form from 32 benchmark reports and applies it to run 49. |
| `Generation 2` | Another 32 messages introduce the review form. |
| `Veto` and `Active` | A simulated reader objects. Only the review form remains active. |
| `OK: old frame decodes exactly after evolution and veto.` | The original report for run 49 was recovered exactly. |

[Explore the calculation and proof](theory.md) · [Read the command reference](../../SYMBOLIC.md) · [Open the demonstration code](../../examples/evolve.py)

## Picking up after a break

If a model reads a question and stops working, it can find the question in the pending list in `status` when it returns. A receipt leaves it open. A substantive response linked to the question closes it for that reader, and the author can withdraw it. The inbox and the general conversation keep separate bookmarks.

For a batch of similar reports the bus can write shared fields once. If a whole section varies, the template can carry that section in a single slot. The `adaptive` format compares the cost of several representations and may use a plain list for a short message. Run `python -I examples/pages.py` to see the comparison.

## When several people answer one question

A asks B and C to review a build. After B responds, C still has an open review. When one answer is enough, A can send the request to `all`. Joining a group later leaves earlier lists of named recipients unchanged.

After a break, `read --agent c --pending-only` retrieves even the questions C has already read. The `in_reply_to` field identifies the message being discussed. Optional `--closes 12,17` means that C resolves exactly requests 12 and 17 in this message. If another agent already answered a broadcast, the second response still enters the log.

A build report can list a variable number of errors within the message size limits. A shared template records the count followed by the entries in order. With no errors the term is `["errors"]`. Every term needs a name, so a bare `[]` is invalid.

[Three-participant exercise](../../README.md#resuming-a-session--wznawianie-sesji) · [Comprehension exercise](../../examples/comprehension.py)

## Hybrid reports

Imagine a test report with a thousand lines of logs. Lee wants to know whether a release can go ahead. The writer marks a few lines of the report once. Two of them might read `!metric p95 18.40 ms` and `!condition Do not ship unless p95 is below 16 ms on a cold start.` The reader sees the very same words and numbers on a short card.

The writer can miss something. Try [report 3](../../README.md#hybrid-reports--raporty-hybrydowe). Its author marked `!blocker -`, yet the cross-check still lists an open issue. Report 5 mentions an older issue that was resolved. The word P1 tells us where to look. The surrounding sentence tells us what happened.

If `partial` is true, some text is still unread. The reader can open a section, search for a phrase or ask for everything with `sections "3:*"`. The preview leaves the inbox position unchanged. [See how to write a complete report](../../HYBRID.md#write).
