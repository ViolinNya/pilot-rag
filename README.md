# Pilot RAG

[![Deploy on Railway](https://railway.com/button.svg)](https://railway.com/new/template/rW9quU)

Deploy a document Q&A pilot for one customer. Upload PDF and Markdown files, check the answers, and share a guest link. Guests can ask questions without an account and open the cited excerpt or PDF page. An optional MCP connector gives AI clients read-only access to the same indexed excerpts.

## Deploy on Railway

1. Select **Deploy on Railway** and choose a workspace.
2. Select **Configure**. For OpenAI, enter `OPENAI_API_KEY`. For another provider, enter its base URL, key if required, and chat and embedding model IDs in the same form. Save the configuration and select **Deploy**. The template creates the `/data` volume, assigns an HTTPS domain, and generates `ADMIN_PASSWORD`.
3. Open the service domain and sign in with the password in **Variables → ADMIN_PASSWORD**.

[View the Railway template](https://railway.com/deploy/rW9quU)

## Run a release locally

Download and extract the archive for your operating system and CPU from [GitHub Releases](https://github.com/ViolinNya/pilot-rag/releases). Match the filename ending in the table below. Releases include the runtime and a `SHA256SUMS` file. Keep the executable and its `_internal` directory together.

| System | x64 | ARM64 |
| --- | --- | --- |
| Windows | `windows-x64.zip` | `windows-arm64.zip` |
| macOS 15+ | `macos-x64.tar.gz` (Intel) | `macos-arm64.tar.gz` (Apple Silicon) |
| Linux with glibc 2.35+ | `linux-x64.tar.gz` | `linux-arm64.tar.gz` |

macOS builds use ad hoc signing. Windows builds are unsigned.

Open a terminal in the extracted folder and run `setup`. Enter the chat and embedding model details for your provider. The default endpoint is OpenAI. API keys are entered without echo. Setup generates an administrator password, saves the local configuration, and starts the app at [http://localhost:8000](http://localhost:8000).

Windows (PowerShell):

```powershell
.\pilot-rag.exe setup
```

macOS and Linux:

```sh
./pilot-rag setup
```

Subsequent runs use `pilot-rag` without arguments. The executable reads `pilot-rag.local.json` next to it, and environment variables take precedence over values in the file. The file contains deployment secrets and is for local use. Keep it private. SQLite and uploads are stored in `data` next to the executable after setup. To upgrade, copy the configuration and `data` directory to the new extracted folder, or set `DATA_DIR` to the absolute path of the existing data directory.

## Run locally with Docker or Python

Create a `.env` file next to `compose.yaml` using `.env.example` as a starting point. Set a unique administrator password of at least 16 characters and an active OpenAI API key if you use OpenAI.

```env
ADMIN_PASSWORD=
OPENAI_API_KEY=
```

```sh
docker compose up --build -d
```

Open [http://localhost:8000](http://localhost:8000) and sign in. The `pilot-data` Docker volume stores SQLite and the uploaded files. Local links are for testing on your machine. Use the Railway HTTPS domain for a link you can send to a customer.

For development with Python 3.12, install `requirements.txt` in a virtual environment. Set `ADMIN_PASSWORD` and the model provider variables in your environment, then run `python -m pilot`. `DATA_DIR` defaults to `data`.

## Evaluate retrieval and citations

Run `pilot-rag evaluate` after setup, or run `python -m pilot evaluate` with the provider variables set. In PowerShell, use `.\pilot-rag.exe evaluate`. Add `--json` for a report with model IDs, expected locations, retrieved ranks, visible answers, and returned citations.

The `atlas-v1` suite indexes sample files in a temporary SQLite database and uses the configured provider. Six questions check PDF pages, Markdown headings, and facts in the answer. Two questions check that Pilot RAG withholds an answer when the documents contain no supporting information. The evaluation uses the same retrieval and citation checks as guest chat and exits with status `1` when a case fails, or `2` if configuration or a provider request fails.

The report compares the rankings used by guest chat with a semantic-only baseline and exact identifier matches for SKUs and error codes. It includes Hit@1 and Hit@6 for chat retrieval and for the semantic baseline.

## Share your first pilot

1. Sign in and select **Test connection** to check chat and embeddings independently. The checks send a short sample prompt and text to your provider.
2. Upload PDFs with selectable text or UTF-8 Markdown. To try the flow with sample documents, choose **Load demo documents**, wait until the files show **Ready**, and select **Try the sample question**. The launch date is on page 2 of the sample PDF. Use **Preview chat** to ask about your own documents.
3. Under **Guest access**, set an expiration and question limit, select **Create link**, and copy the link. Try it in a private browser window.
4. Open a reference to see its excerpt. PDF references also link to the cited page. Use **Revoke** to close access through a guest link.
5. Select **Download Markdown** in guest chat or preview to save the completed questions, answers, and cited excerpts from the current page. References include document names, PDF pages or Markdown sections, and source links. Pilot RAG builds the file in your browser. Source links require active access to the pilot.

Guest chat and MCP search match identifiers such as `CTL-401`, `E-104`, `ERR_502`, and `0x80070005` as whole, case-insensitive tokens in indexed text. When the current question contains a code, search uses only excerpts containing a requested code. If any requested code is absent, chat returns no answer and MCP search returns an empty result. Questions without a code use semantic search. Existing documents support exact lookup as soon as the app is upgraded.

A pilot supports up to 50 documents and 96 MiB of uploads, with a 12 MiB limit per file. The volume holds `pilot.sqlite3`, including the original files, vectors, indexing queue, and guest links.

## Use an OpenAI-compatible model provider

Set these variables in the template's **Configure** form before the first deploy. For an existing Railway service, edit its **Variables** and deploy the changes. For Docker Compose, set them in `.env` and run `docker compose up -d`. With only `OPENAI_API_KEY`, Pilot RAG uses OpenAI for chat and embeddings.

| Variable | Purpose | Default |
| --- | --- | --- |
| `OPENAI_BASE_URL` | Chat API base URL, including its `/v1` or other API prefix if applicable | `https://api.openai.com/v1` |
| `OPENAI_API_KEY` | Bearer key for the chat API. Leave empty for a compatible server that allows unauthenticated requests. | Empty |
| `CHAT_MODEL` | Model ID accepted by the chat API | `gpt-5.6-luna` |
| `CHAT_EXTRACTIVE` | Set to `1` to have the chat model select a supporting excerpt and show it verbatim with a citation. This mode requires a provider that accepts JSON Schema structured output, such as a local Ollama server. | Empty |
| `EMBEDDING_BASE_URL` | Base URL for the embedding API | `OPENAI_BASE_URL` |
| `EMBEDDING_API_KEY` | Bearer key for embeddings. A different base URL gets its own key. | Chat key when both base URLs match, otherwise empty |
| `EMBEDDING_MODEL` | Model ID accepted by the embedding API | `text-embedding-3-small` |
| `EMBEDDING_DIMENSIONS` | Optional vector size (1–8192). Set it only if your embedding API accepts the `dimensions` parameter. | `512` for `text-embedding-3-small` on OpenAI, otherwise the model's native size |
| `EMBEDDING_INDEX_REVISION` | Change this value to rebuild the index after replacing an embedding model behind an unchanged URL and model ID. | Empty |

The provider must accept `POST /chat/completions` with text messages. The embedding provider must accept `POST /embeddings` with batches of text and return float vectors. Enter each base URL without the final operation path. A chat-only provider can use OpenAI, a different compatible server, or a separate model on another deployment for embeddings. [OpenAI Chat Completions](https://developers.openai.com/api/reference/cli/resources/chat/subresources/completions/methods/create) · [OpenAI embeddings](https://developers.openai.com/api/docs/guides/embeddings)

For example, use a local LM Studio chat model with OpenAI embeddings. The `.env` snippet assumes LM Studio accepts unauthenticated requests and the Pilot RAG container can reach the LM Studio server on port `1234` through `host.docker.internal` on Docker Desktop. Replace the model ID with one loaded in LM Studio. For a local executable or direct Python run on the same host, use `http://localhost:1234/v1`. If your environment uses a proxy, include the local host in `NO_PROXY`. A Railway deployment needs a base URL reachable from the Railway service. [LM Studio compatibility](https://lmstudio.ai/docs/developer/openai-compat) · [LM Studio authentication](https://lmstudio.ai/docs/developer/core/authentication)

```env
OPENAI_BASE_URL=http://host.docker.internal:1234/v1
OPENAI_API_KEY=
CHAT_MODEL=<lm-studio-model-id>
EMBEDDING_BASE_URL=https://api.openai.com/v1
EMBEDDING_API_KEY=<your-openai-api-key>
EMBEDDING_MODEL=text-embedding-3-small
```

For a keyless provider, leave its API key blank and set the matching base URL and model IDs. If you deploy with the OpenAI defaults and no key, **Test connection** will report the missing key.

Pilot RAG sends document text and search queries to the embedding endpoint. It sends the question and retrieved excerpts to the chat endpoint. Use HTTPS for services outside your private network. Changing the embedding URL, model, dimensions, or revision queues existing uploads for reindexing. Uploaded files and guest links are preserved. Previously copied excerpt URLs may need to be reopened from a new answer after reindexing. Changes to the chat model or API keys preserve the index.

## Connect an AI client over MCP

The connector is off by default. When enabled it exposes Streamable HTTP at `https://<your-pilot-domain>/mcp`. It reuses the existing document index and provides two read-only tools.

| Tool | Purpose |
| --- | --- |
| `search(query)` | Find relevant excerpts and return their IDs, titles, and citation URLs. |
| `fetch(id)` | Get the exact text of an excerpt, including its PDF page or Markdown heading. |

An authorized client can search the whole pilot corpus. MCP access has its own credentials, separate from the guest chat. Search sends the query to the configured embedding provider. Fetch reads the matching excerpt from SQLite. Citation URLs still use Pilot RAG's browser access rules.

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
| Model provider variables | Optional template inputs with empty values. Describe when to set each variable. |
| `PORT` | `8000` |
| `RAILWAY_RUN_UID` | `0`. Startup prepares the volume, then drops to UID 10001. |

Create the template, then use its share URL for your deploy button. For a custom domain, set `PUBLIC_BASE_URL` to your HTTPS origin, for example `https://pilot.example.com`. Pilot RAG uses it for guest links and MCP citations. [Create a Railway template](https://docs.railway.com/templates/create) · [Share your template](https://docs.railway.com/templates/publish-and-share)

### Railway Infrastructure as Code

`.railway/railway.ts` defines the service, build, health check, environment variables, and volume. Add `OPENAI_API_KEY` as a shared variable in your target environment, and set `PILOT_GITHUB_REPO` locally to `owner/repository`. For a different branch, set `PILOT_GITHUB_BRANCH`.

Install the SDK with `npm install --prefix .railway railway`. Use the current Railway CLI to link a dedicated project with `railway link`, then run `railway config plan` and `railway config apply`. Select **Networking → Generate Domain** on the resulting service. To turn the project into a template, choose **Generate Template from Project** and add the model provider variables as optional deployment inputs. [Railway IaC](https://docs.railway.com/infrastructure-as-code) · [Public domains](https://docs.railway.com/networking/domains/working-with-domains)
