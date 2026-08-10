# Deploy the Flask demo on Render

This repository includes `render.yaml` and `Procfile`.

1. In Render, select **New > Blueprint**.
2. Connect this GitHub repository.
3. Enter a strong value for `LMS_ADMIN_PASSWORD` when prompted.
4. Create the Blueprint and wait for the health check to pass.

`LMS_SECRET_KEY` is generated automatically. The initial administrator email is configured by `LMS_ADMIN_EMAIL`.

## Data persistence

The free Render web-service filesystem is ephemeral. The included SQLite database is therefore suitable only for a short-lived demo: accounts and learning progress can be reset after a restart or redeploy.

For real use, migrate the database to PostgreSQL. A paid persistent disk is another option for a small single-instance deployment; set `LMS_DATABASE_PATH` to a path inside the mounted disk.

Never commit `.env`, `lms.db`, passwords, secret keys, or real student data.
