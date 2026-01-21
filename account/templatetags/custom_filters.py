from django import template

register = template.Library()

@register.filter
def split(value, arg):
    return value.split(arg)

@register.filter
def extract_sale_notes(value):
    if not value:
        return ""
    # Find "Sale notes: " and take the text after until the next part
    start = value.find("Sale notes: ")
    if start == -1:
        return value
    start += len("Sale notes: ")
    # Find the next "Imported from" or end
    end = value.find(" Imported from", start)
    if end == -1:
        return value[start:]
    return value[start:end].strip()