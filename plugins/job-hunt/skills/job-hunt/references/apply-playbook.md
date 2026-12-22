# Filling in applications

Written from real forms filled with a browser extension (Claude in Chrome). With other browser tools the names differ, but the pitfalls are the same. Sites change: for where buttons and fields are, trust the screen over this file. The approval, truth and privacy rules in SKILL.md always apply.

Without browser control, still do everything else: prepare the letter and every answer in one block, give the link, and let the person paste and send.

## Every form

1. Check whose session it is, and that the tab is the right one.
2. **Read the whole form before filling anything**, to the last page. A required video, account or impossible question at the end wastes all the work before it.
3. Wait 2-3 seconds after each page load. Text typed too early disappears.
4. Click and type for real. Setting values from code can look right on screen while the site never received them. (One exception, for long text on LinkedIn, is below.)
5. **Phone country and location are common mistakes**: pick the country from the list first, then type the number, and choose the town from the suggestions.
6. **Check which CV is attached.** Sites preselect an old one.
7. Look for prefilled work history taken from their public profile, and remove what the profile says to hide, unless the form asks for a complete history (then ask first).
8. Read every value back, and look at a screenshot.
9. Untick newsletters, "follow this company" and optional talent pools, unless they want them. Required consent: read what it covers, and flag anything unusual (non-solicitation, content licences) before accepting.
10. Form in a language the person doesn't read? Show each question and answer translated before they approve.
11. Log it as `unconfirmed`, submit according to the approval mode, wait for the confirmation, save the screenshot in `proof/`, and set it to `submitted`.

**Sent, but no confirmation?** Don't press again: it may cause a duplicate. Look for an error on the page or in the console, and ask them to check their email. Only when it's clear nothing arrived, reload and fill it in again. Until then the status is `unconfirmed`, and that's also what you tell them.

After two failed attempts at the same thing (upload, frozen page), hand over that one step and carry on with the rest.

Element references go stale after each page change, so find buttons again on every step.

## LinkedIn Easy Apply

Confirmation: "Your application was sent to …".

- Steps: contact → CV → sometimes "top choice" → questions → review. If the dialog doesn't open, wait and click again.
- The employer also gets a copy of the public profile, so it must already match the CV.
- "Top choice" is limited per month. Use it only for roles they said they care about most.
- The dialog can't always be reached with `querySelector`, and page text returns the page behind it. Use screenshots and element search.
- Prefilled experience: Edit → Delete experience → Remove. This changes only this application.
- "Follow" is ticked on the last page. To give up on one: X → Discard.

**Uploading a file.** The file field exists only at the moment the button is clicked, and clicking opens a system window you can't control. Run this first, click the upload button, find the element "captured-file-input", and upload to it:

```js
window.__origClick = window.__origClick || HTMLInputElement.prototype.click;
HTMLInputElement.prototype.click = function () {
  if (this.type === 'file') {
    this.setAttribute('aria-label', 'captured-file-input');
    this.style.cssText = 'display:block;position:fixed;top:5px;left:5px;z-index:99999;opacity:1';
    if (!this.isConnected) document.body.appendChild(this);
    window.__cap = this; return;
  }
  return window.__origClick.call(this);
}; 'ready'
```

Afterwards, put it back:

```js
if (window.__origClick) HTMLInputElement.prototype.click = window.__origClick; if (window.__cap) window.__cap.style.cssText = 'display:none'; 'restored'
```

**Long text loses characters when typed.** Set it in one go, then click in the field and press End, space, Backspace, so the site notices. Read it back afterwards.

```js
const setv = (e, v) => {
  const p = e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(p, 'value').set.call(e, v);
  e.dispatchEvent(new Event('input', { bubbles: true }));
  e.dispatchEvent(new Event('change', { bubbles: true }));
};
setv(document.activeElement, 'your text');  // click into the field first
```

This works only for ordinary text fields. In a rich-text editor, type.

## Greenhouse

Confirmation: a "Thank you for applying" page. No account needed.

- Get all questions beforehand through the API (see `search.md`), and prepare the answers. Fetch it outside the browser: many pages block it.
- File fields accept uploads directly.
- Dropdowns: click, type the first letters, then click the option or press Return. For the phone country, clicking the option is more reliable.
- Leave the voluntary survey empty.

## Recruitee

Confirmation: address ends in `/applied`.

- Ignores values set by code, after which Send keeps spinning. Reload, and use real clicks and typing for *everything*, including the checkboxes.
- The phone field can turn a number without a country code into another country's.

## Teamtailor

Confirmation: "Thanks for applying". No account needed. Direct upload fields. Some ask for a video: that goes to the person. After an upload the field may look empty to code, so check the screenshot.

## Workable and SmartRecruiters

Prefill work history from the profile or the CV: check it entry by entry. Salary is sometimes asked twice in different formats. Follow the requested format literally.

## Workday, SuccessFactors, Taleo and other portals with accounts

The person creates the account and signs in. Offer to fill in the rest afterwards. These forms often re-read the CV into dozens of fields, with mistakes, so check them all.

## In person

For shops, restaurants and small firms: a printed CV, two sentences to say, and a list of places with quiet hours to visit. Log each one with status `submitted` and a note ("handed in, spoke to the manager"); there's no screenshot.

## Email applications

Draft the message, name the attachments clearly (`Firstname_Lastname_CV.pdf`) and let the person send it, unless they approved sending.

## Common questions

| Question | How to answer |
|---|---|
| Salary | The *quote* number from the profile, in the requested unit. Never reveal the minimum. |
| Right to work / sponsorship | Per country of the job, from the profile. |
| Language level | Use the agreed mapping. When in doubt, the lower option. |
| Years of experience with X | Count from the CV. If it's zero, say zero. |
| Willing to travel, relocate, be on-site | Only what the profile says. Unknown: ask. |
| How did you hear about us? | The real source. |
| Gender, ethnicity, disability, veteran | Blank or "prefer not to say", unless the profile has their own answer. |
| Essay | From the saved stories. No fitting story: ask for one. |
| Contact your current employer? | No, unless they said yes. Referees: only people who agreed. |
| Interview adjustments, or a disability scheme | Never skip silently: some schemes guarantee an interview. Show it and let them choose. |
| Criminal record, health, uncertain immigration status, previous names | The person answers (see `sensitive-situations.md`). |
| "This information is correct" | Recheck every answer first. Then it's covered by their approval. |
| Signature, legal declaration, consent to checks | The person reads and does it. |
| Did you use AI? | The truth. |
