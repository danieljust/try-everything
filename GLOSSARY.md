# Bookings

Personal bookings that a person dictates to a voice app and that a backend stores and serves back by day.

## Language

**Booking**:
A titled entry that starts at a date and time and lasts for a Duration, 30 minutes unless set otherwise. It ends by midnight of its own Day. It is for one or more Members. It may also include Things. No Member or Thing can be in two overlapping Bookings, though Bookings may touch end to start.
_Avoid_: Event, calendar event, appointment, calendar entry

**Member**:
A person in the family who can be in Bookings.
_Avoid_: User, account

**Thing**:
Something the family shares that a Booking can include, such as the car or the PS5.
_Avoid_: Resource, item, asset

**Duration**:
How long a Booking lasts. Defaults to 30 minutes, is at least 15 minutes, and can be as long as the rest of its Day. A whole-day Booking is one that starts at midnight and lasts 24 hours.
_Avoid_: Length, slot size

**Day**:
A calendar date on the clock of the machine that records the Booking. The Backend stores it as given, without a timezone.
_Avoid_: Date (when a Day is meant)

## Roles

**Backend**:
The bookings server. It is the only thing that touches the database.
_Avoid_: API, server

**Voice app**:
The program that takes speech and speaks answers. It is the AI client of the Backend.
_Avoid_: Assistant, bot

**AI client**:
Whatever turns a person's words into concrete requests to the Backend, including resolving relative days like "Friday".

**Router**:
The local proxy between the Voice app and the model providers.
_Avoid_: Proxy, gateway
