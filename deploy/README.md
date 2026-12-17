# Lean deployment (systemd timer)

The package shipped to the server excludes `.env`, `.venv`, `data/`, caches and tests. The service opens no ports.

- Code: `/opt/ai-content-mvp/current`
- Virtual environment: `/opt/ai-content-mvp/venv`
- Secrets: `/etc/ai-content-mvp.env`, mode `0640`, group `ai-content`
- Temporary images: `/run/ai-content-mvp/images`, removed by the service and by systemd
- History: Supabase Postgres
- Articles and media: WordPress
- Logs: `journalctl -u ai-content-mvp.service`

Validate before enabling the timer:

```bash
sudo -u ai-content /opt/ai-content-mvp/venv/bin/python \
  /opt/ai-content-mvp/current/main.py --dry-run --limit 5
systemd-analyze calendar 'Tue *-*-* 12:30:00 America/Sao_Paulo'
```

Rollback:

```bash
sudo systemctl disable --now ai-content-mvp.timer
```
