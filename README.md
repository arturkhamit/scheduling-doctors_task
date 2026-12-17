# Doctor appointment booking

An online service where patients book 30-minute appointments with doctors, and doctors manage their working hours.

**Live app:** https://scheduling-doctors.online
**Repository:** https://github.com/arturkhamit/scheduling-doctors_task

## What is done

**Core**
- Doctors and patients sign up and log in. Signing up as a doctor needs an invite code from the clinic.
- A doctor sets weekly working hours: which days, and up to two shifts a day. Each shift can have a break, for example lunch.
- A patient browses doctors, picks a day in a calendar and a free time, and books it. Appointments last 30 minutes.
- Patients see their upcoming and past appointments. Doctors see their upcoming appointments.

**Optional items**
- **Time zones.** Every user has their own time zone. A doctor sets hours in their own time, and everyone sees every time in theirs. Daylight saving changes are handled.
- **Mobile friendly.** Every page works on a phone screen.
- **Password reset** by an emailed link.
- **One-time code sign-in.** A 6-digit code is sent by email.
- **Doctor–patient chat** for every appointment, with live delivery and an unread counter.
- **Live notifications.** The doctor is told about a new booking. Each side is told when the other cancels.

**Also**
- Either side can cancel an appointment until it starts.
- Protection against abuse: limits on login attempts, sign-ups, emails, bookings and chat messages.

## Assumptions and decisions

**Schedule**
- The schedule repeats every week. Days off and holidays are not supported.
- Appointments start on the hour or the half hour.
- Booking is open for the next 14 days.
- Changing working hours does not cancel appointments already booked.
- Shifts may follow each other directly. A break is a short pause inside a shift; a second shift is for a longer gap.

**Booking**
- A patient can book one appointment per doctor per day. The day is the doctor's local day.
- A patient can hold at most 5 upcoming appointments at once.
- A patient's appointments cannot overlap, even with different doctors.
- A time slot can only be booked by one patient, even if two people click at the same moment.

**Accounts**
- A doctor account needs an invite code, because a doctor must be someone the clinic trusts.
- A password reset link works once, for one hour.
- A sign-in code works once, for 10 minutes, with 5 tries. A new code cancels the previous one.
- Sign-in by code and password reset by email are not available for administrators.

**Chat and notifications**
- The chat belongs to an appointment. Only its doctor and patient can see it.
- The chat is open from the booking until 7 days after the appointment, then it becomes read-only.
- Cancelling an appointment removes its chat.
- Notifications reach only users who have the site open at that moment. Nothing is lost, though: the appointment lists always show the current state.

**Privacy**
- The site never says whether an email has an account when someone asks for a reset link or a sign-in code.

## What I would improve

- Days off, holidays and vacations for doctors.
- A price and appointment length set by each doctor.
- Email reminders before an appointment, and email confirmation of a new account.
- Notifications saved for users who were offline.
- Keep the chat history after a cancellation.
- Let the clinic change the doctor invite code from the admin page.
- A CAPTCHA after repeated failed logins, instead of a short block.
- Send emails in the background, so the reply time cannot hint whether an account exists.
- A database built for many users at once, before real traffic.

## Demo access

Password for all demo accounts: `demo-pass-2026`

| Role | Email | Time zone |
|---|---|---|
| Doctor | olena.kovalenko@example.com | Europe/Kyiv |
| Doctor | james.carter@example.com | America/New_York |
| Doctor | aiko.tanaka@example.com | Asia/Tokyo |
| Doctor | lucas.silva@example.com | Europe/Lisbon |
| Patient | max.mueller@example.com | Europe/Berlin |
| Patient | sofia.rossi@example.com | America/Los_Angeles |
| Patient | arjun.patel@example.com | Asia/Kolkata |

Doctor invite code (for signing up as a new doctor): `doctor-45erRKAftORiXvM_`

The demo accounts already have appointments and chats. They cannot receive email, so use your own email to try password reset and sign-in by code.

## How to run locally

    uv sync
    DJANGO_DEBUG=1 uv run python manage.py migrate
    DJANGO_DEBUG=1 uv run python manage.py seed_demo
    DJANGO_DEBUG=1 uv run python manage.py runserver

Open http://127.0.0.1:8000. The local doctor invite code is `doctor-dev`. Emails are printed in the terminal.

Run the tests:

    DJANGO_DEBUG=1 uv run python manage.py test
