import streamlit as st

try:
    from streamlit_sortables import sort_items
except ModuleNotFoundError as error:
    if error.name != "streamlit_sortables":
        raise
    sort_items = None


def reorder_items(key: str, options: list[str], *, noun: str):
    """Return a new order for a list of distinct labels."""
    if sort_items is not None:
        return sort_items(options, direction="vertical", key=f"{key}-order-{options!r}")

    selected = st.selectbox(f"Move {noun}", options, key=f"{key}-move-{noun}")
    target = st.selectbox("Move before", ["(end)", *options], key=f"{key}-move-target")
    if not st.button("Move", key=f"{key}-move-button") or target == selected:
        return options
    order = [column for column in options if column != selected]
    index = len(order) if target == "(end)" else order.index(target)
    order.insert(index, selected)
    return order


def update(key: str):
    """Update session state to facility persistent behavior."""
    st.session_state[f"{key}-value"] = st.session_state[key]


def persistent_multiselect(label: str, names: list, key: str):
    """Create a multiselect widget in Streamlit that persists its selection state across page reloads.

    :param label: The label for the multiselect widget.
    :param names: A list of options to display in the multiselect.
    :param key: A unique key to store the selection state in Streamlit's session state.
    :return: A list of selected options.
    """
    if f"{key}-value" not in st.session_state:
        st.session_state[f"{key}-value"] = []

    return st.multiselect(
        label,
        names,
        st.session_state[f"{key}-value"],
        key=key,
        on_change=update,
        args=(key,),
    )


def persistent_text_input(label: str, key: str, placeholder: str = ""):
    """Create a persistent text input widget in Streamlit.

    :param label: The label for the text input widget.
    :param key: A unique key to store the text input value in Streamlit's session state.
    :param placeholder: Placeholder text to display in the text input widget (optional).
    :return: The current value of the text input widget.
    """
    if f"{key}-value" not in st.session_state:
        st.session_state[f"{key}-value"] = ""

    text = st.text_input(
        label,
        value=st.session_state[f"{key}-value"],
        key=key,
        on_change=update,
        args=(key,),
        placeholder=placeholder,
    )

    return text if text else ""


def persistent_text_area(
    label: str, key: str, placeholder: str = "", helpstr: str = ""
):
    """Create a persistent text area widget in Streamlit.

    :param label: The label for the text area widget.
    :param key: A unique key to store the text area value in Streamlit's session state.
    :param placeholder: Placeholder text to display in the text area widget (optional).
    :param helpstr: Help text to display alongside the text area widget (optional).
    :return: The current value of the text area widget.
    """
    if f"{key}-value" not in st.session_state:
        st.session_state[f"{key}-value"] = ""

    text = st.text_area(
        label,
        value=st.session_state[f"{key}-value"],
        key=key,
        on_change=update,
        args=(key,),
        placeholder=placeholder,
        help=helpstr,
    )

    return text if text else ""


def toggle(state: str):
    st.session_state[state] = not st.session_state[state]


def toggle_button(label: str, key: str, **kwargs):
    """Create a toggle button in Streamlit.

    :param label: The label for the button.
    :param key: A unique key to store the toggle state in Streamlit's session state.
        unique_key = f"{key}-{label.lower()}"
        state = f"{key}-state"

    on_click and args are overridden.

    :return: The current toggle state (True or False).
    """

    unique_key = f"{key}-{label.lower()}"
    state = f"{key}-state"
    if state not in st.session_state:
        st.session_state[state] = False
    kwargs["on_click"] = toggle
    kwargs["args"] = (state,)
    st.button(
        label,
        key=unique_key,
        **kwargs,
    )
    return st.session_state[state]


if __name__ == "__main__":
    label = "test"
    names = ["test1", "test2"]
    key = "test"
    persistent_multiselect(label, names, f"{key}-multiselect")
    persistent_text_area(label, f"{key}-textarea")
    persistent_text_input(label, f"{key}-textinput")
    toggle_button(label, f"{key}-togglebutton")
