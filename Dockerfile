FROM node:24-bookworm-slim
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev
COPY question-embeddings.mjs ./
COPY scripts/prepare-question-model.mjs ./scripts/
RUN node scripts/prepare-question-model.mjs --directory=/app/models
COPY *.mjs dashboard.html player-dashboard.html ./
COPY live-player/chat-limits.mjs ./live-player/
COPY sm-season.json ./
COPY data/cards/catalog.json ./data/cards/
COPY data/cards/asset-manifest.json ./data/cards/
COPY public/card-assets/ ./public/card-assets/
COPY data/faq/entries.json data/faq/sources.json ./data/faq/
COPY data/question/tabony-snapshot.json data/question/tabony-rules-differences.json data/question/tabony-rules-differences-translations.json ./data/question/
COPY data/question/inofficial-faq-amendments.json ./data/question/
COPY data/question/inofficial-faq-amendments-translations.json ./data/question/
COPY data/rules/ ./data/rules/
COPY data/cards/library/entries.json data/cards/library/manifest.json ./data/cards/library/
ENV NODE_ENV=production
ENV NATIONS_QUESTION_MODEL_DIR=/app/models
CMD ["node", "start-cloud.mjs"]
