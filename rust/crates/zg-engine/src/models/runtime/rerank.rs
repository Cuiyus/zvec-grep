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
        let index = workspace.index().descriptor();
        let saved = index.and_then(|index| index.embedding_configs().get(QWEN_EMBEDDING_REF));
        let embedding_provider =
            index.map(|index| index.default_embedding_model().model().provider());
        let (request_endpoint, request_key) = qwen_overrides(embedding_provider, options);
        let embedding_endpoint = authorization::remote_endpoint(
            QWEN_EMBEDDING_REF,
            request_endpoint.or_else(|| saved.and_then(|runtime| runtime.endpoint.as_deref())),
        )?;
        let endpoint = rerank_endpoint(&embedding_endpoint)?;
        authorization::require_rerank(workspace.source_root(), &endpoint, options.allow_remote)?;
        let key = provider_api_key(
            &config,
            QWEN_EMBEDDING_REF,
            Some(workspace),
            saved,
            request_key,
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

/// Query overrides belong to the index embedding provider; only Qwen settings can
/// supply the reranking service's destination and credentials.
fn qwen_overrides<'a>(
    embedding_provider: Option<&str>,
    options: &'a ContextOptions,
) -> (Option<&'a str>, Option<&'a str>) {
    if embedding_provider == Some("qwen") {
        (options.endpoint.as_deref(), options.api_key.as_deref())
    } else {
        (None, None)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rerank_never_reuses_third_party_endpoint_or_key_overrides() {
        let options = ContextOptions {
            endpoint: Some("https://configured.test/v1".into()),
            api_key: Some("provider-specific-test-key".into()),
            ..Default::default()
        };
        for provider in [Some("http"), Some("local"), None] {
            assert_eq!(qwen_overrides(provider, &options), (None, None));
        }
        assert_eq!(
            qwen_overrides(Some("qwen"), &options),
            (options.endpoint.as_deref(), options.api_key.as_deref())
        );
    }
}
