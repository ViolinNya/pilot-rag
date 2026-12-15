# Pilot RAG

[![Deploy on Railway](https://railway.com/button.svg)](https://railway.com/new/template/rW9quU)

Deploy a document Q&A pilot for one customer. Upload PDF and Markdown files, check the answers, and share a guest link. Guests can ask questions without an account and open the cited excerpt or PDF page. An optional MCP connector gives AI clients read-only access to the same indexed excerpts.

## Deploy on Railway

1. Select **Deploy on Railway** and choose a workspace.
2. Enter `OPENAI_API_KEY`, save the configuration, and select **Deploy**. The template creates the `/data` volume, assigns an HTTPS domain, and generates `ADMIN_PASSWORD`.
3. Open the service domain and sign in with the password in **Variables → ADMIN_PASSWORD**.

[View the Railway template](https://railway.com/deploy/rW9quU)

## Run locally

Create a `.env` file next to `compose.yaml`. Set a unique administrator password of at least 16 characters and an active OpenAI API key.

```env
ADMIN_PASSWORD=
OPENAI_API_KEY=
```

```sh
docker compose up --build -d
```

Open [http://localhost:8000](http://localhost:8000) and sign in. The `pilot-data` Docker volume stores SQLite and the uploaded files. Local links are for testing on your machine. Use the Railway HTTPS domain for a link you can send to a customer.

For development with Python 3.12, install `requirements.txt` in a virtual environment. Set `ADMIN_PASSWORD` and `OPENAI_API_KEY` in your environment, then run `python -m pilot`. `DATA_DIR` defaults to `data`.

## Share your first pilot

1. Sign in, upload PDFs with selectable text or UTF-8 Markdown, and wait until the files show **Ready**.
2. Choose **Preview chat** and ask a question that the documents answer.
3. Under **Guest access**, set an expiration and question limit, select **Create link**, and copy the link. Try it in a private browser window.
4. Open a reference to see its excerpt. PDF references also link to the cited page. Use **Revoke** to close access through a guest link.

A pilot supports up to 50 documents and 96 MiB of uploads, with a 12 MiB limit per file. Pilot RAG sends document text to OpenAI to create embeddings. It sends the question and retrieved excerpts to the Responses API for chat. The default chat model is `gpt-5.6-luna`. Set `CHAT_MODEL` to override it. The volume holds `pilot.sqlite3`, including the original files, vectors, indexing queue, and guest links.

## Connect an AI client over MCP

The connector is off by default. When enabled it exposes Streamable HTTP at `https://<your-pilot-domain>/mcp`. It reuses the existing document index and provides two read-only tools.

| Tool | Purpose |
| --- | --- |
| `search(query)` | Find relevant excerpts and return their IDs, titles, and citation URLs. |
| `fetch(id)` | Get the exact text of an excerpt, including its PDF page or Markdown heading. |

An authorized client can search the whole pilot corpus. MCP access has its own credentials, separate from the guest chat. Search sends the query to OpenAI to create an embedding. Fetch reads the matching excerpt from SQLite. Citation URLs still use Pilot RAG's browser access rules.

### Codex and clients that accept a bearer token

1. Add `PILOT_MCP_TOKEN` to the deployed service's variables, or to your local `.env`. Generate a random token with `python -c "import secrets; print(secrets.token_urlsafe(32))"` and redeploy or restart.
2. Set the same token in the environment of the client. For Codex, add the following to `config.toml`, replacing the example URL. [Codex MCP configuration](https://developers.openai.com/codex/mcp)
3. Reload the client and ask it to look up a fact in the Pilot RAG documents and cite the source.

```toml
[mcp_servers.pilot_rag]
url = "https://<your-pilot-domain>/mcp"
bearer_token_env_var = "PILOT_MCP_TOKEN"
```

### ChatGPT with OAuth

Configure an existing OAuth 2.1 issuer that supports authorization code with S256 PKCE and issues RS256-signed JWT access tokens. Create a dedicated audience and grant the read scope only to users who should access this pilot. Register the exact redirect URI shown by ChatGPT or use a supported dynamic client registration method. [OpenAI OAuth requirements](https://developers.openai.com/plugins/build/auth)

Add these variables to the Pilot RAG service and redeploy.

| Variable | Value |
| --- | --- |
| `PILOT_MCP_OAUTH_ISSUER` | The HTTPS issuer, exactly as it appears in the access token's `iss` claim. |
| `PILOT_MCP_OAUTH_JWKS_URL` | The issuer's HTTPS signing-key URL. |
| `PILOT_MCP_OAUTH_AUDIENCE` | The audience configured for this pilot. |
| `PILOT_MCP_OAUTH_SCOPE` | The required scope, `pilot:read` by default. |

In ChatGPT on the web, open **Plugins → Add custom MCP server**, use your HTTPS `/mcp` URL, and choose **OAuth**. Supply your OAuth client details if you registered a client in advance. Pilot RAG advertises its protected resource metadata and verifies the signature, issuer, audience, expiration, and scope of each access token. [Add a custom MCP server](https://developers.openai.com/api/docs/guides/custom-mcp-server)

## Create your own Railway template

In Railway, open **Workspace settings → Templates → New Template** and use your GitHub repository as the source for one service.

| Service setting | Value |
| --- | --- |
| Build | Root `Dockerfile` |
| Health check | `/health` |
| Public networking | Railway HTTP domain, port `8000` |
| Persistent volume | `/data`, 512 MB or larger |
| Replicas | 1 |
| `ADMIN_PASSWORD` | `${{secret(48)}}` |
| `OPENAI_API_KEY` | Required at deploy time, with an empty default |
| `PORT` | `8000` |
| `RAILWAY_RUN_UID` | `0`. Startup prepares the volume, then drops to UID 10001. |

Create the template, then use its share URL for your deploy button. For a custom domain, set `PUBLIC_BASE_URL` to your HTTPS origin, for example `https://pilot.example.com`. Pilot RAG uses it for guest links and MCP citations. [Create a Railway template](https://docs.railway.com/templates/create) · [Share your template](https://docs.railway.com/templates/publish-and-share)

### Railway Infrastructure as Code

`.railway/railway.ts` defines the service, build, health check, environment variables, and volume. Add `OPENAI_API_KEY` as a shared variable in your target environment, and set `PILOT_GITHUB_REPO` locally to `owner/repository`. For a different branch, set `PILOT_GITHUB_BRANCH`.

Install the SDK with `npm install --prefix .railway railway`. Use the current Railway CLI to link a dedicated project with `railway link`, then run `railway config plan` and `railway config apply`. Select **Networking → Generate Domain** on the resulting service. To turn the project into a template, choose **Generate Template from Project** and make `OPENAI_API_KEY` a required input. [Railway IaC](https://docs.railway.com/infrastructure-as-code) · [Public domains](https://docs.railway.com/networking/domains/working-with-domains)
