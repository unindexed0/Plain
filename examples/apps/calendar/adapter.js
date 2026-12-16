/* jQuery UI Datepicker reads only these validated ISO date properties.
 * The host and transport are owned by Plain, and the select/save fallback remains. */
PlainKeyedComponents.register("book-date", function (host, props, choose) {
    const dates = options => new Set(options.filter(s => /^\d{4}-\d\d-\d\d$/.test(s)));
    let allowed = dates(props.options);
    const calendar = jQuery(host).datepicker({
        dateFormat: "yy-mm-dd",
        defaultDate: props.value,
        beforeShowDay(date) {
            return [allowed.has(jQuery.datepicker.formatDate("yy-mm-dd", date)), ""];
        },
        onSelect(value) {
            if (!choose(value)) return;
            requestAnimationFrame(() => {
                if (host.isConnected) host.querySelector("a.ui-state-active")?.focus();
            });
        }
    });
    host.setAttribute("role", "group");
    host.setAttribute("aria-label", props.label);
    return {
        update(next) {
            const focused = host.contains(document.activeElement);
            allowed = dates(next.options);
            calendar.datepicker("setDate", next.value);
            host.setAttribute("aria-label", next.label);
            if (focused) host.querySelector("a.ui-state-active")?.focus();
        },
        dispose() {
            calendar.datepicker("destroy");
        }
    };
});
