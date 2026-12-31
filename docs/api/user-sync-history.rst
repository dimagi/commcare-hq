User Sync History
=================

Overview
--------
**Purpose**
    Find out when mobile workers synced (the first sync at or after a given
    time, and the latest sync), and which CommCare version they last used.

**Resource name:** ``user-sync-history``

**Base URL**

.. code-block:: text

    https://www.commcarehq.org/a/[domain]/api/user-sync-history/v1/

**Method:** ``GET``

**Authentication:** API key only, sent in the ``Authorization`` header as
``ApiKey <username>:<api_key>``.

**Permissions Required:** View Mobile Workers and Access APIs. Not available
to location-restricted users or API keys.

.. note::
    Only available to projects with the CommCare Connect feature flag.

Request & Response Details
--------------------------

**Input Parameters**

=========== ==================================================================
Parameter   Description
=========== ==================================================================
user_id     Required, repeatable. A mobile worker's ID. At most 100.
since       Optional. ISO 8601 date or datetime (UTC if no timezone).
            Use ``Z`` or encode ``+`` as ``%2B``. Without it,
            ``first_sync`` is ``null``.
app_id      Optional. Only count syncs of this application (not a build ID).
=========== ==================================================================

**Sample Input**

.. code-block:: text

    /a/[domain]/api/user-sync-history/v1/?user_id=a1b2...&user_id=c3d4...&since=2026-12-01T06:00:00Z

**Sample Output**

.. code-block:: json

    {
      "users": [
        {
          "user_id": "a1b2...",
          "first_sync": "2026-12-01T06:02:11.000000Z",
          "last_sync": "2026-12-02T08:14:03.000000Z",
          "commcare_version": "2.53.1"
        }
      ]
    }

Users are returned in the order requested. IDs that are not mobile workers
in the project are left out. Times are in UTC. Any of ``first_sync``,
``last_sync`` and ``commcare_version`` can be ``null``.

**Errors:** ``400`` for invalid parameters, ``401`` for a missing or invalid
API key, ``403`` for missing permissions, ``404`` if the feature flag is off,
``429`` when throttled (see ``Retry-After``).

Notes
-----

- Web Apps, app preview and "login as" restores are not counted.
- A sync's time is when HQ built the restore, which may be before the
  device downloaded it, or even if it never did.
- HQ deletes older sync records when a device submits a form, and only
  guarantees 56 days of history. So ``first_sync`` can be later than the
  real first sync, but never earlier. Query soon after ``since`` for the
  best answer.
- If a worker has no counted syncs, ``last_sync`` falls back to the latest
  sync stored on the user, which can include Web Apps restores and use the
  device's clock. To tell whether a worker synced after ``since``, use
  ``first_sync``, not ``last_sync``.
- ``commcare_version`` is the version shown in HQ's User Last Activity
  report: from the worker's last form submission, or else their last used
  device. It ignores ``app_id``.
