# Languages and Telegram profile

Bundled YAML locales cover EN, RU, UK, BE, simplified ZH, DE, ES, Brazilian PT, JA and FR. Enable the required codes under `bot.languages`. The default remains configurable; use `default_language: en` for an English fallback. Telegram user `language_code` is normalized without using names, telephone numbers or IP addresses: `EN-us` → `en`, `pt-BR` → `pt`, `zh-CN` → `zh`. Inquiry contents are never translated.

Email envelope labels, decoding/size-limit notices and skipped-attachment reasons use the instance default language. Subjects, message bodies and attachment bytes are preserved; filenames are only sanitized by the existing safety rules. Operational logs remain technical English and do not contain inquiry contents.

Keep full custom locale files in the instance's `localization.directory`. The original required keys remain required. New optional keys fall back to the matching bundled language, then English for custom languages without a bundled translation. A custom `delivered` or other supplied template is preserved. Templates use the existing named placeholders; do not rename them, add attribute access or conversions. `hello_text_only` is used when Telegram attachments are disabled.

To add a language, translate a bundled YAML file, retain the keys and template parameters, enable its code in `bot.languages`, and add public profile texts if needed. Run the tests and `--check-config` before applying the profile.

## Explicit profile synchronization

Profile texts belong to instance configuration, not to the generic Relay package:

```yaml
bot:
  name: Contact Team
  default_language: en
  languages: [en, ru]
  profile:
    en:
      name: Contact Team
      short_description: Contact the project.
      description: Send a question, feedback or a collaboration proposal.
    ru:
      name: Контакты проекта
      short_description: Связь с автором проекта.
      description: Здесь можно задать вопрос, оставить отзыв или предложить сотрудничество.
```

Each configured profile language requires all three non-empty fields. Maximum lengths are 64, 120 and 512 Unicode characters respectively. Include the default language; its values are also applied to Telegram's empty `language_code`. No instance brand is included in the standard package. Omitting `bot.profile` leaves profile texts untouched and synchronizes command menus only.

```sh
tg-contact-relay --config /etc/tg-contact-relay/example/config.yaml --sync-profile --dry-run
tg-contact-relay --config /etc/tg-contact-relay/example/config.yaml --sync-profile
```

The dry run reads current values and prints field/scope differences without writing. Application reads the plan, updates only differences, then re-reads every readable field and verifies its value. A partial failure exits nonzero; rerun after resolving it. Telegram error text and tokens are not printed. Only definite, bounded `retry_after` responses are retried; uncertain transport outcomes are reconciled on the next explicit run.

The command synchronizes names, short descriptions, descriptions and command menus. User menus contain only public commands; administrative menus use explicit allowed-member scopes. Scope discovery does not grant authorization. Extra languages and unrelated scopes are left untouched. Profile pictures, welcome media and username are never changed. Starting or restarting the Relay does not write profile fields or menus; run this command explicitly after changing translations or enabled features.
