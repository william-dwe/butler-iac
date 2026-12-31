# Cloudflare Email Routing: receive mail for the zone and forward it to the owner's inboxes. Sending is unchanged (Gmail SMTP).
# Two stages, so mail is never pointed at a destination that is not ready. See terraform/README.md, "Email Routing".
# Which aliases exist and where they forward both stay out of this public repo: MAIL_ROUTES in stack.env maps each
# inbox to its aliases, e.g. {me@example.com: [name1, name2]}. No quotes: see terraform/README.md, "Email Routing".
locals {
  # Unmarked because for_each keys may not be sensitive; inbox addresses are marked again where they are used.
  mail_routes = yamldecode(nonsensitive(var.mail_routes) == "" ? "{}" : nonsensitive(var.mail_routes))
  # Hashed keys, so inbox addresses don't show up in resource names.
  mail_inboxes = { for inbox, names in local.mail_routes : substr(sha256(inbox), 0, 8) => inbox }
  # Alias -> inbox key.
  mail_aliases = merge([for id, inbox in local.mail_inboxes : { for a in local.mail_routes[inbox] : a => id }]...)
}

# Cloudflare emails each address a link; a rule cannot forward to it until the link is clicked.
resource "cloudflare_email_routing_address" "this" {
  for_each = local.mail_inboxes

  account_id = var.account_id
  email      = sensitive(each.value)
}

# Turns Email Routing on, which creates its MX and DKIM records. Refused while other MX records exist.
resource "cloudflare_email_routing_dns" "this" {
  count = var.mail_cutover ? 1 : 0

  zone_id = data.cloudflare_zone.this.zone_id

  depends_on = [module.dns]

  lifecycle {
    precondition {
      condition     = length(local.mail_aliases) > 0
      error_message = "Set MAIL_ROUTES before the cutover, or mail would have nowhere to go."
    }
    precondition {
      condition     = length(local.mail_aliases) == length(flatten(values(local.mail_routes)))
      error_message = "An alias is listed twice in MAIL_ROUTES."
    }
    precondition {
      condition     = alltrue([for a in keys(local.mail_aliases) : can(regex("^[a-z0-9._+-]+$", a))])
      error_message = "MAIL_ROUTES aliases are the part before @, in lowercase."
    }
  }
}

resource "cloudflare_email_routing_rule" "this" {
  for_each = { for a, id in local.mail_aliases : a => id if var.mail_cutover }

  zone_id  = data.cloudflare_zone.this.zone_id
  name     = each.key
  enabled  = true
  matchers = [{ type = "literal", field = "to", value = "${each.key}@${var.zone_name}" }]
  actions  = [{ type = "forward", value = [cloudflare_email_routing_address.this[each.value].email] }]

  depends_on = [cloudflare_email_routing_dns.this]
}
