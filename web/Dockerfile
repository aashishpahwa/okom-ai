# Vite inlines VITE_* at BUILD time, not runtime. They are therefore build args, and
# changing an API URL means rebuilding this image -- not restarting the container.
FROM node:24-alpine AS build

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .

ARG VITE_API_URL
ARG VITE_BETTER_AUTH_URL
ENV VITE_API_URL=$VITE_API_URL
ENV VITE_BETTER_AUTH_URL=$VITE_BETTER_AUTH_URL

RUN npm run build

FROM nginx:1.27-alpine
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
