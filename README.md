
# Bookmark Manager

## Next Steps
- [x] Implement health checks
- [ ] Improve Ollama failure monitoring and retry workflows
- [ ] Move off of transformers to Ollama
- [ ] Add tags to bookmark summary
- [ ] Implement embeddings for comparisons
- [ ] Containerize the application with Docker

# Usage
* Run the cli app
* Paste your new urls into ingest.txt
* Type bulk_ingest in the cli
* Type `resummarize` to requeue URLs with a null title or summary
* In the web UI, click `Resummarize` on a bookmark to regenerate its summary, then `Refresh` the table.
* In a terminal window, run `python3 cli_app.py`
* Type 'consume'. URLs will be consumed from ingest.txt and added to the database.
* Check in the input/history file to version control.
* Watch RabbitMq at http://24.199.116.58/. If there were any errors, investigate and then run the retry commands
* Verify results show up at book.camjohnson.me

# Deployment
## Prerequisites
* SSH access to the destination server
* rsync installed on both local and remote machines
* Python 3 installed on the destination server
* Sudo access on the destination server (for systemd service installation)
* A working Firefox installation on the destination server. The service uses the server's Firefox as resolved by Selenium; no binary path is configured in the repo.

## Environment Setup
1. Create an environment file (e.g., `.env` or `.env.production`) with the required configuration:
   ```
   DATABASE_URL=postgresql://...
   RABBITMQ_URL="..."
   RABBITMQ_PORT=...
   RABBITMQ_USERNAME="..."
   RABBITMQ_PASSWORD="..."
    HEALTHCHECK_URL="https://example.com/healthcheck"  # Optional: URL for healthcheck pings
    WSJ_USERNAME="..."  # Optional: Wall Street Journal login
    WSJ_PASSWORD="..."  # Optional: Wall Street Journal login
    SELENIUM_PROFILE_DIR=".selenium-profile"  # Optional: persistent Firefox profile
    SELENIUM_PAGE_LOAD_TIMEOUT=60  # Optional: page load timeout in seconds
    SELENIUM_HEADLESS=true  # Optional: run Firefox without a display
    ```

## Deployment Steps
1. Make the deployment script executable (if not already):
   ```
   chmod +x deploy.sh
   ```

2. Run the deployment script:
   ```
   ./deploy.sh <destination_server> <destination_path> [env_file]
   ```

   Parameters:
   - `destination_server`: SSH address (e.g., user@example.com)
   - `destination_path`: Full path on the remote server where the application will be deployed
   - `env_file`: (Optional) Path to the environment file (defaults to `.env`)

   Example:
   ```
   ./deploy.sh 192.168.68.58 /home/cameron/bookmark-manager .env.production
   ```

3. The script will:
   - Stop any running instances of the application on the destination server
   - Transfer the application files to the destination server
   - Install system dependencies using `setup.sh`
   - Set up a Python virtual environment and install dependencies
   - Verify that a fresh headless Selenium session starts using the server's Firefox and configured geckodriver
   - Install a systemd service to automatically start the application on system boot
   - Start the application as a systemd service

## Deployment passwords

`deploy.sh` opens one SSH connection and reuses it for transfers and remote commands. If you log in with a password, SSH asks once. The server can still ask for a separate `sudo` password: the privileged steps share one remote terminal, but the server's sudo timeout and policy still apply.

To avoid the SSH password and leave only the server's sudo prompt, set up an SSH key once (use an existing key if you already have one):

```bash
ssh-keygen -t ed25519
ssh-copy-id cameron@cameron-server
ssh-add ~/.ssh/id_ed25519  # if using a passphrase and an SSH agent is running
ssh cameron@cameron-server  # confirm key login before deploying
```

## Auto-start Feature
The application is set up to start automatically when the server boots up using systemd. The systemd service:
- Runs the application in the background
- Automatically restarts the application if it crashes
- Logs output to the app.log file in the application directory

## Summaries and bookmark embeddings

Summarization prefers semantic article text over page navigation. Short articles use one Ollama call; long articles are summarized in chunks and combined into one Markdown summary. Calls run outside the queue event loop. The GPT-OSS chat request sets a 16,384-token context, uses low reasoning, and starts with a 2,048-token generation budget (including hidden reasoning). If Ollama reports that generation hit the limit, the worker discards the incomplete result and retries once with 4,096 tokens. The worker budgets at most 7,168 UTF-8 bytes per formatted prompt, a conservative bound rather than a token count.

See `.env.sample` for the prompt size, chunk, round, call, and time limits. The default per-call chat timeout is 300 seconds, and the 1,200-second summary budget is checked around each call (it does not interrupt an in-flight request). If summarization fails or hits a limit, the message goes to the summarize dead-letter queue. A failed forced resummarization leaves the previous summary saved.

Bookmark embeddings use `embeddinggemma` by default and the existing pgvector database. Bookmarks and the existing Stella book vectors use different models and cannot be compared directly. Configure `VECTOR_DATABASE_URL` in the worker's production environment; it must point to the same vector database as `worker-api`. Set `BOOKMARK_EMBEDDING_MODEL` consistently in both services to choose another model. The Ollama server must support `/api/embed` and have the selected model installed. The default model has been tested with 768-dimensional vectors; inspect a small sample of results before backfilling the full library. When Ollama rejects a summary for exceeding the embedding context, the worker splits it near paragraph or word boundaries, embeds all chunks with truncation disabled, then weights the vectors by chunk length and normalizes the result. The aggregate is a retrieval heuristic and can rank differently from a single embedding. If a chunk fails or a limit is reached, the worker saves no partial vector.

Before deploying this worker, apply [`002_bookmark_embedding_policy.sql`](bookmark_library/library_db/migrations/002_bookmark_embedding_policy.sql) and [`003_bookmark_bulk_jobs.sql`](bookmark_library/library_db/migrations/003_bookmark_bulk_jobs.sql), in order, to **the vector database**, not the bookmark database. For a fresh install, apply [`001_bookmark_summary_vectors.sql`](bookmark_library/library_db/migrations/001_bookmark_summary_vectors.sql) first. Back up and verify the target before applying migrations. Existing successful single-vector embeddings do not need to be rebuilt. A normal backfill retries failed embeddings and regenerates obsolete policies.

After deploying the worker, backfill from the server using its production environment:

```bash
cd ~/bookmark-manager
.venv/bin/python scripts/backfill_bookmark_embeddings.py --dry-run
.venv/bin/python scripts/backfill_bookmark_embeddings.py --limit 25
.venv/bin/python scripts/backfill_bookmark_embeddings.py
```

The script skips current embeddings and recalculates missing or stale summaries. It does not automatically delete orphaned vectors. It reports failures and exits nonzero on error; it can be rerun. `--force` recalculates every eligible bookmark. The frontend's Update Embeddings action asks the worker to enqueue one job per eligible bookmark. The worker publishes in batches using a separate connection with publisher confirms, and skips bulk jobs that are already queued. An interrupted batch can still leave a few duplicate messages if a publish succeeded just before the connection or database transaction failed. To recover work lost by purging the embedding queue, use the backfill script directly; a purge does not clear confirmed-job markers in the database. Embedding counts are a useful coverage signal, not proof that every vector is current: a summary can change without changing the total.

## Health Checks
The application includes a periodic health check system that pings an external healthcheck endpoint every 15 minutes. This helps monitor that the application is still running properly.

To use this feature:
1. Set the `HEALTHCHECK_URL` environment variable to your healthcheck service URL (e.g., UptimeRobot, Healthchecks.io, or your own monitoring service)
2. The application will automatically send a GET request to this URL every 15 minutes
3. If the request fails, an error will be logged but the application will continue running

If no `HEALTHCHECK_URL` is specified, a default URL is used (https://example.com/healthcheck) which serves as a no-op.

## Managing the Service
You can manage the service using standard systemd commands:

1. Check service status:
   ```
   sudo systemctl status bookmark-manager.service
   ```

2. Stop the service:
   ```
   sudo systemctl stop bookmark-manager.service
   ```

3. Start the service:
   ```
   sudo systemctl start bookmark-manager.service
   ```

4. Disable auto-start on boot:
   ```
   sudo systemctl disable bookmark-manager.service
   ```

5. Enable auto-start on boot:
   ```
   sudo systemctl enable bookmark-manager.service
   ```

6. View logs:
   ```
   sudo journalctl -u bookmark-manager.service -f
   ```

On stop or restart, the worker stops starting new jobs and gives active ones up to 10 seconds to finish. It then closes its RabbitMQ connection so unacknowledged deliveries can be retried. A blocking request may still be running in a Python thread; the systemd unit caps the stop at 30 seconds. Install the updated unit and reload systemd when deploying this change (`deploy.sh` does both).

# Old notes
Install python dev tools: `sudo apt-get install python3-dev`
`sudo apt-get install build-essential`
sudo apt install python2-dev
sudo apt-get install libxml2-dev libxslt-dev

Ignore all the reqs and just use Python 3.9

Actually you can't, because of https://askubuntu.com/questions/1239829/modulenotfounderror-no-module-named-distutils-util
Going to try deleting requirements.txt and installing manually. I think part of the problem is some packages aren't compatible with 3.10, but I can't use 3.9 because of Debian.

The deployment setup installs geckodriver 0.37.0, which supports the Firefox 152 series used on the server. Selenium is pinned to 4.34.2 and the deploy script runs a headless startup smoke test before restarting the service.
Then venv isn't gonna pick it up because it's not in the path, so you have to move geckodriver manually into the venv bin folder
https://stackoverflow.com/questions/65318382/expected-browser-binary-location-but-unable-to-find-binary-in-default-location


pip freeze > requirements.txt How do I add a path to PYTHONPATH in virtualenv, Sometimes the trickiest part of setting up a virtual environment on Windows is finding your python distribution. If the installer didn't add it to your PATH variable,​  Then do any of the following steps: Create or modify an entry for python.pythonPath with the full path to the Python executable (if you edit settings.json Windows: "python.pythonPath": "c:/python36/python.exe", macOS/Linux: "python.pythonPath": "/home/python36/python", You can also use

You can add to the python path in the settings, view all interpreters, and then the little 'Paths' button but it's not doing anything

I don't get it, the pycharm /usr/bin folder in the paths selection has different content than ls in terminal.
Maybe pycharm needs sudo permissions. Forget it this is too much trouble.

Pyppeteer also is crashing, won't work with the installed version.

Ok I'm pretty sure it's because I was running PyCharm through flatpak. Use the jetbrains toolbox instead.

# Bookmark Manager

## RabbitMQ Implementation

The application uses RabbitMQ for asynchronous processing of bookmarks. The implementation includes:

1. **Connection Pooling**: Connections are reused to avoid the overhead of creating new connections for each message.
2. **Automatic Reconnection**: The system automatically attempts to reconnect if the connection to RabbitMQ is lost.
3. **Error Handling**: Comprehensive error handling with logging for better debugging.
4. **Dead Letter Queues**: Failed messages are sent to dead letter queues for later inspection and retry.
5. **Graceful Shutdown**: The system properly closes connections and channels during shutdown.

### Testing RabbitMQ Connection

You can test the RabbitMQ connection by running:

```bash
python tests/test_rabbitmq.py
```

This will test both the background task system and direct queue operations.

### RabbitMQ Setup

The application will automatically create the necessary queues and exchanges on startup. However, if you need to manually set them up or if the RabbitMQ server was reset, here's what you need to create:

1. The main queues:
   - bookmark_manager_ingest_url
   - bookmark_manager_summarize_url

2. The dead letter queues:
   - dead_letter_queue_bookmark_manager_ingest_url
   - dead_letter_queue_bookmark_manager_summarize_url

3. The dead letter exchange:
   - dead_letter_exchange (type: direct)

4. The bindings:
   - Bind dead_letter_queue_bookmark_manager_ingest_url to dead_letter_exchange with routing key bookmark_manager_ingest_url
   - Bind dead_letter_queue_bookmark_manager_summarize_url to dead_letter_exchange with routing key bookmark_manager_summarize_url

5. Queue arguments:
   - For bookmark_manager_ingest_url and bookmark_manager_summarize_url, set:
     - x-dead-letter-exchange: dead_letter_exchange
     - x-dead-letter-routing-key: [queue name]

You can create these using the RabbitMQ Management UI or via the command line.

### Management UI Steps:
1. Go to the Exchanges tab and add a new exchange named 'dead_letter_exchange' with type 'direct'
2. Go to the Queues tab and add all four queues
3. For each main queue, go to its page and add the arguments under the "Add binding" section
4. For each dead letter queue, add a binding to the dead_letter_exchange with the corresponding routing key

### Retrying Failed Messages

If messages end up in the dead letter queue, you can retry them using the `retry_failed` function:

```python
from bookmark_library.queue.rabbitmq import retry_failed

# Retry failed messages for a specific queue
retry_failed("bookmark_manager_ingest_url")
retry_failed("bookmark_manager_summarize_url")
```

### Monitoring

You can monitor the RabbitMQ queues using the RabbitMQ Management UI. The application logs detailed information about queue operations, which can be found in the application logs.
