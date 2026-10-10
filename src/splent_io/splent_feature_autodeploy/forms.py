from flask_wtf import FlaskForm


class DeploymentActionForm(FlaskForm):
    """Nothing but the CSRF token, so Check now, Pause and Resume cannot be
    triggered from another site. One instance renders all three buttons."""
