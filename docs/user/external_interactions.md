# External Interactions

This document describes external dependencies and prerequisites for this App to operate, including system requirements, API endpoints, interconnection or integrations to other applications or services, and similar topics.

## External System Integrations

### From the App to Other Systems

This app utilizes the GMAIL Api to retrieve circuit maintenance notices via email.

## Nautobot API endpoints

### Rest API

The app includes the following REST API endpoints; see the Swagger section for the full schema.

- Circuit Maintenance: `/api/plugins/circuit-maintenance/circuit-maintenances/`
- Circuit Impact: `/api/plugins/circuit-maintenance/circuit-impacts/`
- Notification Source (read-only): `/api/plugins/circuit-maintenance/notification-sources/`
- Parsed Notification (read-only): `/api/plugins/circuit-maintenance/parsed-notifications/`
- Raw Notification (read-only): `/api/plugins/circuit-maintenance/raw-notifications/`

Notes on a Circuit Maintenance are Nautobot core Notes, available through `/api/extras/notes/`.

### GraphQL API

Circuit Maintenance and Circuit Impact objects are available for GraphQL queries.
