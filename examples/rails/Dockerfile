# SPDX-License-Identifier: Apache-2.0
# A Rails application, made while the image is built, so that a run only
# starts it. Compilers stay in the first stage.
FROM docker.io/library/ruby:3.4-alpine AS build
RUN apk add --no-cache build-base yaml-dev tzdata git
RUN gem install -N rails -v 8.1.4.1
COPY template.rb /template.rb
RUN rails new /app --minimal --skip-git --skip-docker --skip-ci --skip-test -m /template.rb
WORKDIR /app
ENV RAILS_ENV=production BUNDLE_WITHOUT=development:test DATABASE_URL=sqlite3:storage/production.sqlite3
RUN bin/rails db:migrate \
  && bundle clean --force \
  && bundle exec bootsnap precompile -j 1 --gemfile app/ lib/ config/ \
  && rm -rf /usr/local/bundle/cache log/* tmp/pids

FROM docker.io/library/ruby:3.4-alpine
RUN apk add --no-cache tzdata yaml
COPY --from=build /usr/local/bundle /usr/local/bundle
COPY --from=build /app /app
WORKDIR /app
ENV RAILS_ENV=production BUNDLE_WITHOUT=development:test DATABASE_URL=sqlite3:storage/production.sqlite3
EXPOSE 3000
CMD ["bin/rails", "server", "-b", "0.0.0.0", "-p", "3000"]
