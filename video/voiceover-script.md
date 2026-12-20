# Voiceover script

Video: `sop-learning-explainer.mp4`, 2:47.9 long, no audio track.
Voice: warm, clear, unhurried, about 155 to 165 words per minute.

## How to sync

Generate **one audio file per line**, named `01.mp3` to `19.mp3`, and start each at the time shown. "Fits in" is the longest the clip can run before the next scene. If one is longer, raise the voice speed slightly.

Put the files in `video/voice/` and run this from the project folder to place every line and write the finished video:

```bash
bash video/add-voiceover.sh
```

`narration.txt` is the same words as plain text. `subtitles.srt` is a caption file you can upload with the video. Its timings are estimates until the voice is generated.

| # | Start | Fits in | Line | On screen |
|---|---|---|---|---|
| 01 | 0:00.3 | 9.8 s | When a company updates a procedure, the training usually starts over. Everyone sits through the whole course again, even when only a few rules changed. | Motion graphic: everyone restarts the course |
| 02 | 0:10.5 | 8.7 s | SOP Learning fixes that. It teaches each person what changed, plus anything they've forgotten, and skips what they already know. | Motion graphic: changed + forgotten, known is skipped |
| 03 | 0:20.0 | 9.2 s | Let's start as an admin. Upload a procedure as text, Markdown, PDF or Word, give it a category, and publish. | Admin signs in and adds the SOP |
| 04 | 0:29.6 | 7.6 s | Gemini reads the document, splits it into small teachable concepts, then writes the questions and lessons for each one. | Live processing stages (sped up) |
| 05 | 0:37.6 | 5.5 s | Our expense policy becomes eight concepts, each tied to the original text. | The 8 extracted concepts |
| 06 | 0:43.5 | 7.4 s | Later, the policy changes. The admin uploads version two, and the platform compares it with version one. | Admin uploads version 2 |
| 07 | 0:51.3 | 8.1 s | Six concepts changed. Two didn't. The receipt limit, for example, dropped from fifty dollars to twenty-five. | Version diff, receipt rule highlighted |
| 08 | 0:59.8 | 10.4 s | Admins can add a diagram to any concept, and refine it in plain English. Ask for the twenty-five dollar rule in green, and it updates. | Visual studio, diagram turns green |
| 09 | 1:10.8 | 11.0 s | Now, the employee side. Jane already passed version one, so she keeps credit for what stayed the same. Her dashboard shows one thing to do next. | Blue wipe, Jane signs in, her dashboard |
| 10 | 1:22.2 | 10.1 s | First, a quick check on the two unchanged concepts. She remembers one, but slips on the approval rules, so that goes back into her course. | Pre-assessment and results |
| 11 | 1:32.7 | 7.7 s | Her update course has seven short lessons. Each one opens with exactly what changed, backed by a diagram. | Update course, what changed, diagram |
| 12 | 1:40.8 | 4.0 s | She can read it, or listen to the narration. | Lesson narration playing |
| 13 | 1:45.2 | 11.3 s | And if something isn't clear, she can just ask. The live voice tutor answers from the procedure itself. | Live voice tutor: question and answer appear after the line |
| 14 | 1:56.9 | 6.5 s | Then she takes the assessment. Six of seven concepts pass. She misses spending limits. | Assessment, 6 of 7 passed |
| 15 | 2:03.8 | 9.0 s | So instead of repeating the course, she gets one lesson, on the one concept she missed, and new questions when she retries. | One-lesson review course and retake |
| 16 | 2:13.2 | 4.7 s | This time she passes, and she's fully up to date. | Passed, dashboard all at 100% |
| 17 | 2:18.3 | 9.2 s | Back on the admin side, that progress is already there: who's up to date, who needs help, and the history behind it. | Employee list and Jane's profile |
| 18 | 2:27.9 | 13.4 s | Under the hood, it runs on Google Cloud Run, with Firestore, Cloud Storage and Secret Manager. Gemini writes the content. Plain code does the grading, and decides what each person needs to learn. | Google Cloud diagram, then Gemini writes / Code decides |
| 19 | 2:41.7 | 6.1 s | SOP Learning. Learn what changed. Skip what you know. | Logo, tagline, live URL |

## Notes

- Line 13 ends early on purpose. Leave the silence: the tutor's question and answer appear on screen there.
- Say SOP as three letters: "S-O-P". Say Firestore as "fire store".
- Music, if you add any: quiet and instrumental, well below the voice.
