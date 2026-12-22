# CV and letters

## CV

People want a CV that looks good *and* that recruiter software reads completely. In practice a first version is too plain, and the redesign then cuts the very text the software needs. Avoid that loop:

1. **Ask about style first** (quick interview: skip this, use a clean one-page layout): plain, modern or bold? Any example they like? Which channels: upload, email, or a portal with its own fields?
2. **Settle the content**, then style it. Start from the latest CV and their public profile. Confirm dates, titles and what to leave out.
3. **Redesign without losing facts.** Compare the extracted text before and after. Anything missing must be a decision, not an accident.
4. **Get the look from** hierarchy, spacing, one accent colour and perhaps a small line of results. Keep all text as real text: nothing important only in an image, header, text box or multi-column table.
5. **Show the first page early**, before finishing the rest.

**No CV yet?** Build it from the quick interview: name and contact, one line on what they're looking for, availability, work (what they *really* did, where, when), education, certificates, languages. One page. Include unpaid and family work and call it what it is; a relative isn't an independent referee. Don't invent job titles, qualities ("hard-working team player") or references.

Length depends on the path: one page for starters, trades and shift work, two for most others, long for academia. Use the local conventions for paper size (A4 or US Letter), photo and date of birth (expected in some countries, unwanted in others).

**Check before calling it done**, on the PDF that will be sent:
- `pdftotext -layout cv.pdf -` : sensible reading order, all contact details, dates, titles and target keywords present, separators not lost.
- `pdfinfo` for page count, `pdffonts` for embedded fonts.
- `pdftoppm -r 80 -png` and look at *every* page: overflow, nearly empty pages, stray headers.
- These come with the free Poppler tools. If they're missing, use any PDF library to extract the text and another way to view the pages. Say which checks you couldn't do.
- Hidden names: search the text *and* the document properties.
- No "Present" on a job that ended.

Only say it's readable for recruiter software after doing this. Add a plain skills line using the words that appear in their target ads, as far as they're true. Then show it and get a yes before attaching it anywhere.

When positioning changes something visible ("available part-time"), check it doesn't contradict the roles being applied for.

For licensed professions, put registration status, number and country at the top.

## Tailoring

One good CV per direction is usually enough. For a role scoring 5, reorder bullets and match the ad's terms where true. If they want two directions (say management and specialist), make two versions and log which one was sent.

## Letters

Write one when there's a field or upload for it and the path expects it. Shift work and trades: two or three sentences. Otherwise one page at most:

- Open with why this role, using something specific from the ad.
- Two or three facts from the CV that match its main needs, with numbers.
- What they'd bring, concretely.
- Name the most obvious gap in one honest line, if there is one.
- Practical: right to work, languages, start date.

Then check it sentence by sentence: *where in the CV or the profile does this come from?* No source means cut it or ask. The dangerous sentences are the pleasant ones: "regularly presented to boards", "comfortable with being in the office", "built it end to end".

Match the ad's language if they can write it at that level. Otherwise use English, and don't hide it. Write like a person: no stock phrases, no "I am thrilled".
