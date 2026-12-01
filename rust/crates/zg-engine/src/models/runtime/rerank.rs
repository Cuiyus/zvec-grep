//! A request-scoped lease on the remote reranker with its destination and cancellation token.

use tokio_util::sync::CancellationToken;

use crate::{
    EngineError, EngineResult,
    api::context::ContextOptions,
    authorization, config,
    domain::{
        Workspace,
        model::{
            RerankScore,
            reranking::{QWEN_EMBEDDING_REF, QWEN_RERANK_MODEL, rerank_endpoint},
        },
    },
    models::backends::QwenRerank,
    workspace::credentials::provider_api_key,
};

pub(crate) struct RemoteReranker {
    model: &'static str,
    backend: QwenRerank,
    signal: Option<CancellationToken>,
}

impl RemoteReranker {
    pub(crate) fn for_context(
        workspace: &Workspace,
        options: &ContextOptions,
    ) -> EngineResult<Option<Self>> {
        match options.rerank_model.as_deref().map(str::trim) {
            None | Some("" | "rules") => return Ok(None),
            Some(QWEN_RERANK_MODEL) => {}
            Some(_) => {
                return Err(EngineError::invalid_argument(
                    "ZVEC_GREP_RERANK_MODEL must be rules or qwen3.7-text-rerank",
                ));
            }
        }
        // Resolve the same Qwen provider key and endpoint used by remote embedding,
        // even when the retrieval index itself uses local embeddings.
        let config = config::read()?;
        let saved = workspace
            .index()
            .descriptor()
            .and_then(|index| index.embedding_configs().get(QWEN_EMBEDDING_REF));
        let embedding_endpoint = authorization::remote_endpoint(
            QWEN_EMBEDDING_REF,
            options
                .endpoint
                .as_deref()
                .or_else(|| saved.and_then(|runtime| runtime.endpoint.as_deref())),
        )?;
        let endpoint = rerank_endpoint(&embedding_endpoint)?;
        authorization::require_rerank(workspace.source_root(), &endpoint, options.allow_remote)?;
        let key = provider_api_key(
            &config,
            QWEN_EMBEDDING_REF,
            Some(workspace),
            saved,
            options.api_key.as_deref(),
        )?
        .ok_or_else(|| {
            EngineError::permission_denied(
                "Qwen reranking requires the configured Qwen API key or ZVEC_GREP_API_KEY",
            )
        })?;
        Ok(Some(Self {
            model: QWEN_RERANK_MODEL,
            backend: QwenRerank::new(endpoint, &key)?,
            signal: options.signal.clone(),
        }))
    }

    pub(crate) fn model(&self) -> &'static str {
        self.model
    }

    pub(crate) async fn scores(
        &self,
        query: &str,
        documents: &[String],
    ) -> EngineResult<Vec<RerankScore>> {
        self.backend
            .scores(query, documents, self.signal.as_ref())
            .await
    }
}
