from argon2 import PasswordHasher
from config import DB_NAME
import DatabaseHandler
import argparse
import getpass
import sys

password_hasher = PasswordHasher()

def confirm_password(username, action, password):
    if action == "add":
        prompt = f"Proceeding to add the new user {username}.\nEnter the password again to confirm: "
    else:
        prompt = f"Proceeding to modify the existing user {username}.\nEnter the modified password again to confirm: "

    password_confirmation = getpass.getpass(prompt)
    if password_confirmation != password:
        print("The passwords do not match. Aborting.")
        return False
    return True


def user_add(args):
    if not args.password:
        print("This operation requires you to input a password too, use \"user add <username> <password>\".")
        return 1

    if DatabaseHandler.get_db(DB_NAME, "users", args.username):
        print("This user already exists, use \"user modify/remove <username>\".")
        return 1

    if not confirm_password(args.username, "add", args.password):
        return 1

    DatabaseHandler.set_db(DB_NAME, "users", args.username, "passhash", password_hasher.hash(args.password))
    print(f"The user {args.username} added to ./Data/{DB_NAME} successfully!")
    return 0


def user_modify(args):
    if not args.password:
        print("This operation requires you to input a password too, use \"user modify <username> <password>\".")
        return 1

    if not DatabaseHandler.get_db(DB_NAME, "users", args.username):
        print("This user does not exist, use \"user add <username> <password>\".")
        return 1

    if not confirm_password(args.username, "modify", args.password):
        return 1

    DatabaseHandler.set_db(DB_NAME, "users", args.username, "passhash", password_hasher.hash(args.password))
    print(f"The user {args.username} modification applied to ./Data/{DB_NAME} successfully!")
    return 0


def user_remove(args):
    if not DatabaseHandler.get_db(DB_NAME, "users", args.username):
        print("This user does not exist, use \"user add <username> <password>\".")
        return 1

    if not confirm_action(f"Proceeding to remove the existing user {args.username}. Are you sure you want to continue? (Y/N): "):
        return 1

    DatabaseHandler.execute(DB_NAME, ("DELETE FROM users WHERE id = ?", (args.username,)))
    print(f"The user {args.username} was removed from the ./Data/{DB_NAME} successfully!")
    return 0


def confirm_action(prompt):
    while True:
        answer = input(prompt).strip().lower()
        if answer in ("y", "yes"):
            return True
        
        if answer in ("n", "no"):
            print("Aborted.")
            return False
        
        print("Please enter Y or N.")


def truncate_amount(value):
    if value.lower() == "all":
        return "all"

    try:
        number = int(value)
        if number <= 0:
            raise
    except:
        raise argparse.ArgumentTypeError("Must be a positive number")

    return number


def log_truncate(args):
    try:
        count = DatabaseHandler.execute(DB_NAME, ("SELECT COUNT(*) FROM logs",)).fetchone()[0]
    except:
        print("The logs table does not exist in the database. No logs to truncate.")
        return 0
    
    if args.lines == "all":
        lines = count
    else:
        lines = args.lines

    lines = min(lines, count)
    direction = args.direction or "bottom"
    if not confirm_action(f"Proceeding to truncate the {lines} from {direction} of the stored logs. Are you sure you want to continue? (Y/N): "):
        return 1

    if lines:
        if args.lines == "all":
            DatabaseHandler.execute(DB_NAME, ("DELETE FROM logs",))
        
        elif direction == "top": # ! ASC sort order (oldest first)
            DatabaseHandler.execute(DB_NAME, ("DELETE FROM logs WHERE id IN (SELECT id FROM logs ORDER BY id ASC LIMIT ?)", (lines,),))
        
        else:                    # ! DESC sort order (newest first)
            DatabaseHandler.execute(DB_NAME, ("DELETE FROM logs WHERE id IN (SELECT id FROM logs ORDER BY id DESC LIMIT ?)", (lines,),))
    
    print(f"The stored logs were truncated successfully in ./Data/{DB_NAME}!")
    return 0


def build_parser():
    # # General parser description
    parser = argparse.ArgumentParser(description="Manage WebInterface users and stored logs.")
    groups = parser.add_subparsers(dest="group")

    # ! User group parser setup
    user_parser = groups.add_parser("user", aliases=["users"], help="Manage users")
    user_commands = user_parser.add_subparsers(dest="command")

    # # Add user parser setup
    add_parser = user_commands.add_parser("add", help="Add a user")
    add_parser.add_argument("username")
    add_parser.add_argument("password", nargs="?")
    add_parser.set_defaults(handler=user_add)

    # # Modify user parser setup
    modify_parser = user_commands.add_parser("modify", help="Modify a user's password")
    modify_parser.add_argument("username")
    modify_parser.add_argument("password", nargs="?")
    modify_parser.set_defaults(handler=user_modify)

    # # Remove user parser setup
    remove_parser = user_commands.add_parser("remove", help="Remove a user")
    remove_parser.add_argument("username")
    remove_parser.set_defaults(handler=user_remove)

    # ! Log group parser setup
    log_parser = groups.add_parser("log", aliases=["logs"], help="Manage stored logs")
    log_commands = log_parser.add_subparsers(dest="command")

    # # Truncate log parser setup
    truncate_parser = log_commands.add_parser("truncate", help="Truncate stored logs")
    truncate_parser.add_argument(
        "lines",
        nargs="?",
        type=truncate_amount,
        default="all",
        help="Number of lines to remove, or 'all' (default: all)",
    )
    truncate_parser.add_argument(
        "direction",
        nargs="?",
        choices=("top", "bottom"),
        help="Which end to remove lines from (default: bottom)",
    )
    truncate_parser.set_defaults(handler=log_truncate)

    # ? Add the groups and commands
    group_parsers = {
        "user": user_parser,
        "users": user_parser,
        "log": log_parser,
        "logs": log_parser,
    }
    command_parsers = {
        ("user", "add"): add_parser,
        ("user", "modify"): modify_parser,
        ("user", "remove"): remove_parser,
        ("users", "add"): add_parser,
        ("users", "modify"): modify_parser,
        ("users", "remove"): remove_parser,
        ("log", "truncate"): truncate_parser,
        ("logs", "truncate"): truncate_parser,
    }
    return parser, group_parsers, command_parsers


def main(argv=None):
    try:
        if argv is None:
            argv = sys.argv[1:]

        parser, group_parsers, command_parsers = build_parser()
        if not argv:
            parser.print_help()
            return 0
        
        # # #################### General Help handling #####################################################
        if argv == ["help"]:
            parser.print_help()
            return 0
        
        # # #################### Help handling For Groups ##################################################
        if len(argv) == 1 and argv[0] in group_parsers:
            group_parsers[argv[0]].print_help()
            return 0
        
        if len(argv) == 2 and argv[1] == "help" and argv[0] in group_parsers:
            group_parsers[argv[0]].print_help()
            return 0
        
        # # #################### Help handling For Commands ################################################
        if len(argv) == 2 and tuple(argv) in command_parsers:
            command_parsers[tuple(argv)].print_help()
            return 0
        
        if (len(argv) == 3 and argv[2] == "help" and tuple(argv[:2]) in command_parsers):
            command_parsers[tuple(argv[:2])].print_help()
            return 0
        
        # ? Parse and if no handler found, print help
        args = parser.parse_args(argv)
        handler = getattr(args, "handler", None)

        if handler is None:
            parser.print_help()
            return 0
        return handler(args)

    finally:
        DatabaseHandler.close_all_db_connections()


if __name__ == "__main__":
    raise SystemExit(main())