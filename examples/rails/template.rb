# SPDX-License-Identifier: Apache-2.0
# What `rails new` is told to add: a list of talks, and settings for an
# application served over plain HTTP on this machine.
gem "bootsnap", require: false
inject_into_file "config/boot.rb", %(require "bootsnap/setup"\n), after: %(require "bundler/setup" # Set up gems listed in the Gemfile.\n)

after_bundle do
  generate :scaffold, "Talk", "title:string"
  route %(root "talks#index")
  environment <<~RUBY, env: "production"
    # A key of its own for each start, unless one is given: an image that
    # anyone can pull holds no secret.
    config.secret_key_base = ENV.fetch("SECRET_KEY_BASE") { SecureRandom.hex(64) }
    # Ruby's compiler writes arm64 code while the application runs, and nautra
    # has to translate that code again: without it, pages come sooner.
    config.yjit = false
  RUBY
  # A browser keeps no session cookie marked secure on a page it was served
  # over HTTP, and then every form is refused.
  gsub_file "config/environments/production.rb", /config\.(assume|force)_ssl = true/, 'config.\1_ssl = false'
end
